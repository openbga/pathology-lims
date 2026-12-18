"""One declaration for each look-up: its fixed wording, its input, and every field it can return
with that field's class (ported from OpenBGA Lab Ops, assistants.schema).

A field with no declaration is never returned: projecting a row with an undeclared field raises,
and assistants/tests/test_lookups.py runs every look-up so the build fails first. The Assistant
access page lists the fields from these same declarations. Nothing in a declaration comes from a
record or a client.
"""

from collections.abc import Callable, Mapping
from dataclasses import KW_ONLY, dataclass
from functools import cached_property

from django.urls import reverse

from .base import origin
from .models import Disclosure

PAGE_SIZE = 50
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


@dataclass(frozen=True)
class Context:
    user: object
    tools: tuple[str, ...] = ()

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
    label: str
    disclosure: str
    kind: str = "string"
    _: KW_ONLY
    many: bool = False
    nullable: bool = False

    def __post_init__(self):
        if self.disclosure not in Disclosure.values or not self.label:
            raise ValueError("Every field a look-up returns needs a label and a class.")
        if self.kind not in {"string", "integer", "boolean"}:
            raise ValueError("Choose a supported field type.")

    def schema(self):
        schema = {"type": self.kind}
        if self.many:
            schema = {"type": "array", "items": schema, "maxItems": PAGE_SIZE}
        if self.nullable:
            schema["type"] = [schema["type"], "null"]
        return {**schema, "description": self.label}

    def accepts(self, value):
        if value is None:
            return self.nullable
        if self.many:
            return (
                isinstance(value, list)
                and len(value) <= PAGE_SIZE
                and all(_is(self.kind, item) for item in value)
            )
        return _is(self.kind, value)


def _is(kind, value):
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, str)


def page(query, offset, limit):
    """One page in the query's stated order, and the offset of the next page or None."""
    rows = list(query[offset : offset + limit + 1])
    return rows[:limit], offset + limit if len(rows) > limit else None


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: dict[str, dict]
    fields: Mapping[str, Field]
    handler: Callable[[Context, dict], Result]
    _: KW_ONLY
    many: bool = False
    order: str = ""  # the stated order of a list, in the look-up's description

    def __post_init__(self):
        if not self.fields or not all(
            isinstance(name, str) and name and isinstance(value, Field)
            for name, value in self.fields.items()
        ):
            raise ValueError("A look-up must declare every field it returns.")
        if self.many and not self.order:
            raise ValueError("A list states its order.")

    @cached_property
    def input_schema(self):
        properties = {**self.arguments, **(PAGING if self.many else {})}
        return {"type": "object", "properties": properties, "additionalProperties": False}

    def output_schema(self):
        row = {
            "type": "object",
            "properties": {name: value.schema() for name, value in self.fields.items()},
            "required": list(self.fields),
            "additionalProperties": False,
        }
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
        return [
            (disclosure.label, labels)
            for disclosure in Disclosure
            if (
                labels := [
                    value.label for value in self.fields.values() if value.disclosure == disclosure
                ]
            )
        ]

    def parse(self, raw):
        """The checked arguments with their defaults. Anything undeclared is refused."""
        if raw is None:
            raw = {}
        properties = self.input_schema["properties"]
        if not isinstance(raw, dict) or raw.keys() - properties.keys():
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
            sent = {self.fields[name].disclosure for row in data["items"] for name in row}
        else:
            data = self._row(result.data)
            sent = {self.fields[name].disclosure for name in data}
        return data, tuple(sorted(sent))

    def _row(self, row):
        if not isinstance(row, dict) or row.keys() != self.fields.keys():
            # Never name the field or its value: the message can reach a log.
            raise ValueError("A look-up returned an undeclared field or left one out.")
        if not all(self.fields[name].accepts(value) for name, value in row.items()):
            raise ValueError("A look-up returned a value that does not match its declaration.")
        return dict(row)
