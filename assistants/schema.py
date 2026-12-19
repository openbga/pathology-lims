"""One declaration for each look-up: its fixed wording, its input, and every field it can return
with that field's class (ported from OpenBGA Lab Ops, assistants.schema).

A field with no declaration is never returned: projecting a row with an undeclared field raises,
and assistants/tests/test_lookups.py runs every look-up so the build fails first. The Assistant
access page lists the fields from these same declarations. Nothing in a declaration comes from a
record or a client.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import KW_ONLY, dataclass
from datetime import date
from functools import cached_property

from django.urls import reverse

from .base import origin
from .models import Disclosure

PAGE_SIZE = 50
# The most rows of one kind (parts, slides) a single record's answer carries.
NESTED_LIMIT = 500
_MAX_OFFSET = 2147483647
PAGING = {
    "offset": {
        "type": "integer",
        "minimum": 0,
        "maximum": _MAX_OFFSET,
        "default": 0,
        "description": "Skip this many rows. Use next_offset from the previous page.",
    },
    "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": PAGE_SIZE,
        "default": PAGE_SIZE,
        "description": f"Return at most this many rows, up to {PAGE_SIZE}.",
    },
}


class InvalidArguments(Exception):
    """Fixed guidance only: the message never repeats what was sent."""


class Refusal(Exception):
    """A look-up's fixed answer instead of data (no such record, say): its message is fixed text
    in the code, never anything from a record or the input."""


@dataclass(frozen=True)
class Context:
    user: object
    tools: tuple[str, ...] = ()
    # The connection the call came through, for the access record of a case it opens.
    connection_id: int | None = None

    def url(self, route, *args):
        """The address of the record's page in the application."""
        return origin() + reverse(route, args=args)


@dataclass(frozen=True)
class Result:
    data: dict | list[dict]
    _: KW_ONLY
    next_offset: int | None = None


@dataclass(frozen=True)
class Field:
    """One field a look-up can return, with its class. `kind="rows"` is a list of at most
    NESTED_LIMIT rows, each with exactly the declared `fields` (scalar fields, each with its own
    class): the parts or slides of one record."""

    label: str
    disclosure: str
    kind: str = "string"
    _: KW_ONLY
    many: bool = False
    nullable: bool = False
    fields: Mapping[str, Field] | None = None

    def __post_init__(self):
        if self.disclosure not in Disclosure.values or not self.label:
            raise ValueError("Every field a look-up returns needs a label and a class.")
        if self.kind not in {"string", "integer", "boolean", "rows"}:
            raise ValueError("Choose a supported field type.")
        if (self.kind == "rows") != (self.fields is not None):
            raise ValueError("A list of rows declares its fields, and only a list of rows does.")
        if self.fields is not None and not (
            self.fields
            and all(
                isinstance(name, str) and name and isinstance(value, Field)
                for name, value in self.fields.items()
            )
            and all(value.kind != "rows" for value in self.fields.values())
        ):
            raise ValueError("Declare every field of a row, one level deep.")
        if self.fields is not None and any(
            value.disclosure != self.disclosure for value in self.fields.values()
        ):
            raise ValueError("A list of rows has the class of every field in it.")

    def schema(self):
        if self.kind == "rows":
            return {
                "type": "array",
                "items": _object(self.fields),
                "maxItems": NESTED_LIMIT,
                "description": self.label,
            }
        schema = {"type": self.kind}
        if self.many:
            schema = {"type": "array", "items": schema, "maxItems": PAGE_SIZE}
        if self.nullable:
            schema["type"] = [schema["type"], "null"]
        return {**schema, "description": self.label}

    def labelled(self):
        """(class, label) of this field; a list of rows as "Parts (Letter, Procedure)"."""
        if self.kind != "rows":
            return [(self.disclosure, self.label)]
        labels = ", ".join(value.label for value in self.fields.values())
        return [(self.disclosure, f"{self.label} ({labels})")]

    def sent(self, value):
        """The classes this value sent: a list of values, or of rows, sends its class only when not
        empty."""
        if self.kind != "rows" and not self.many:
            return {self.disclosure}
        return {self.disclosure} if value else set()

    def accepts(self, value):
        if self.kind == "rows":
            return (
                isinstance(value, list)
                and len(value) <= NESTED_LIMIT
                and all(
                    isinstance(row, dict)
                    and row.keys() == self.fields.keys()
                    and all(self.fields[name].accepts(item) for name, item in row.items())
                    for row in value
                )
            )
        if value is None:
            return self.nullable
        if self.many:
            return (
                isinstance(value, list)
                and len(value) <= PAGE_SIZE
                and all(_is(self.kind, item) for item in value)
            )
        return _is(self.kind, value)


def _object(fields):
    return {
        "type": "object",
        "properties": {name: value.schema() for name, value in fields.items()},
        "required": list(fields),
        "additionalProperties": False,
    }


def _is(kind, value):
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, str)


def _fits(spec, value):
    """A string argument within its declared length, choices, pattern and date format."""
    if len(value) > spec["maxLength"]:
        return False
    if "enum" in spec and value not in spec["enum"]:
        return False
    if "pattern" in spec and not re.fullmatch(spec["pattern"], value, re.ASCII):
        return False
    if spec.get("format") == "date":
        try:
            # The last representable day is refused too: a range ends the day after its last.
            return date.fromisoformat(value) < date.max
        except ValueError:
            return False
    return True


def _lists_text(fields):
    """Whether any field, or any field of a row, is a list of clinical-text values."""
    return any(
        value.many and value.disclosure == Disclosure.CLINICAL_TEXT
        for field in fields.values()
        for value in (field, *(field.fields or {}).values())
    )


def page(query, offset, limit):
    """One page in the query's stated order, and the offset of the next page or None."""
    rows = list(query[offset : offset + limit + 1])
    return rows[:limit], offset + limit if len(rows) > limit else None


@dataclass(frozen=True)
class Tool:
    """One look-up. `arguments` maps each argument to its JSON Schema, or is a function giving
    that map when first asked (choices registered by other apps once they are ready)."""

    name: str
    title: str
    description: str
    arguments: dict[str, dict] | Callable[[], dict[str, dict]]
    fields: Mapping[str, Field]
    handler: Callable[[Context, dict], Result]
    _: KW_ONLY
    many: bool = False
    order: str = ""  # the stated order of a list, in the look-up's description
    required: tuple[str, ...] = ()
    case_work: bool = False  # patient information: only through a connection approved for it
    # One case's narrative, on top of case work: only through a connection approved for both, and
    # never in a list.
    clinical_text: bool = False
    # A patient's identifying details, on top of case work: only through a connection approved for
    # both, never in a list, and only to an account that may see patient information (`allowed`).
    # With clinical_text too, signed text: a signed report version's narrative, only through a
    # connection approved for all three.
    patient_identity: bool = False
    # Whether this account may use the look-up, where not every staff role may (the rule of the
    # page): a look-up it may not use is neither offered nor listed, and the handler checks again.
    allowed: Callable[[object], bool] | None = None

    def __post_init__(self):
        if not self.fields or not all(
            isinstance(name, str) and name and isinstance(value, Field)
            for name, value in self.fields.items()
        ):
            raise ValueError("A look-up must declare every field it returns.")
        if self.many and not self.order:
            raise ValueError("A list states its order.")
        classes = {
            value.disclosure
            for field in self.fields.values()
            for value in (field, *(field.fields or {}).values())
        }
        if self.patient_identity and self.clinical_text:
            # Signed text: one signed version's narrative, which names the patient, so only for a
            # connection approved for both and an account that may see patient information. The
            # narrative is clinical text; the patient's identifying details are not sent with it.
            if not (
                self.case_work
                and not self.many
                and not _lists_text(self.fields)
                and self.allowed is not None
                and Disclosure.CLINICAL_TEXT in classes
                and classes <= {Disclosure.CASE_WORK, Disclosure.CLINICAL_TEXT}
            ):
                raise ValueError(
                    "A signed-text look-up is case work, answers for one version, checks who may "
                    "use it and returns clinical text without patient identity."
                )
        elif self.patient_identity:
            if not (
                self.case_work
                and not self.clinical_text
                and not self.many
                and self.allowed is not None
                and Disclosure.PATIENT_IDENTITY in classes
                and classes <= {Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY}
            ):
                raise ValueError(
                    "A patient-identity look-up is case work, answers for one patient, checks who "
                    "may use it and returns patient identity."
                )
        elif Disclosure.PATIENT_IDENTITY in classes:
            raise ValueError("Only a patient-identity look-up returns patient identity.")
        elif self.clinical_text:
            # One case's narrative: a part's text in its rows, never a list of values.
            if not (
                self.case_work
                and not self.many
                and not _lists_text(self.fields)
                and Disclosure.CLINICAL_TEXT in classes
                and classes <= {Disclosure.CASE_WORK, Disclosure.CLINICAL_TEXT}
            ):
                raise ValueError(
                    "A clinical-text look-up is case work, answers for one case and returns "
                    "clinical text."
                )
        elif Disclosure.CLINICAL_TEXT in classes:
            raise ValueError("Only a clinical-text look-up returns clinical text.")
        elif (classes == {Disclosure.CASE_WORK}) != self.case_work or (
            not self.case_work and Disclosure.CASE_WORK in classes
        ):
            raise ValueError("A case-work look-up returns case work only, and only it does.")

    def usable_by(self, user):
        return self.allowed is None or bool(self.allowed(user))

    @cached_property
    def input_schema(self):
        arguments = self.arguments() if callable(self.arguments) else self.arguments
        for spec in arguments.values():
            if spec["type"] == "string" and "maxLength" not in spec:
                raise ValueError("A text argument states its longest length.")
            if spec["type"] == "integer" and not {"minimum", "maximum"} <= spec.keys():
                raise ValueError("A number argument states its range.")
        if not set(self.required) <= arguments.keys():
            raise ValueError("A required argument must be declared.")
        properties = {**arguments, **(PAGING if self.many else {})}
        schema = {"type": "object", "properties": properties, "additionalProperties": False}
        if self.required:
            schema["required"] = list(self.required)
        return schema

    def output_schema(self):
        row = _object(self.fields)
        if not self.many:
            return row
        return {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": row, "maxItems": PAGE_SIZE},
                "next_offset": {"type": ["integer", "null"], "minimum": 0},
            },
            "required": ["items", "next_offset"],
            "additionalProperties": False,
        }

    def describe(self):
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "outputSchema": self.output_schema(),
            "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
        }

    def fields_listed(self):
        """(class label, [field labels]) for the Assistant access page, from these declarations,
        in the order of the classes."""
        labelled = [pair for value in self.fields.values() for pair in value.labelled()]
        return [
            (disclosure.label, labels)
            for disclosure in Disclosure
            if (labels := [label for kind, label in labelled if kind == disclosure])
        ]

    def parse(self, raw):
        """The checked arguments with their defaults. Anything undeclared is refused."""
        if raw is None:
            raw = {}
        properties = self.input_schema["properties"]
        if not isinstance(raw, dict) or raw.keys() - properties.keys():
            raise InvalidArguments
        if not set(self.required) <= raw.keys():
            raise InvalidArguments
        args = {}
        for name, spec in properties.items():
            if name not in raw and "default" not in spec:
                continue
            value = raw.get(name, spec.get("default"))
            # JSON numbers such as 1.0 are integral to JSON Schema; a slice needs an integer.
            if spec["type"] == "integer" and isinstance(value, float) and value.is_integer():
                value = int(value)
            if not _is(spec["type"], value):
                raise InvalidArguments
            if spec["type"] == "integer" and not spec["minimum"] <= value <= spec["maximum"]:
                raise InvalidArguments
            if spec["type"] == "string" and not _fits(spec, value):
                raise InvalidArguments
            args[name] = value
        return args

    def project(self, result):
        """The answer and the classes it sent. An undeclared or mistyped field raises."""
        if self.many:
            if not isinstance(result.data, list) or len(result.data) > PAGE_SIZE:
                raise ValueError("A list look-up returns at most one page of rows.")
            data = {
                "items": [self._row(row) for row in result.data],
                "next_offset": result.next_offset,
            }
            rows = data["items"]
        else:
            data = self._row(result.data)
            rows = [data]
        sent = {kind for row in rows for name in row for kind in self.fields[name].sent(row[name])}
        return data, tuple(sorted(sent))

    def _row(self, row):
        if not isinstance(row, dict) or row.keys() != self.fields.keys():
            # Never name the field or its value: the message can reach a log.
            raise ValueError("A look-up returned an undeclared field or left one out.")
        if not all(self.fields[name].accepts(value) for name, value in row.items()):
            raise ValueError("A look-up returned a value that does not match its declaration.")
        return dict(row)
