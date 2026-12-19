"""Report template files: one saved version as documented JSON, and its import as a new template.

The format is `pl.report-template-file/1`, described in docs/workflows.md under "Move a template
to another installation". A file names case types and procedures by code. The importing
installation matches each code to its own active entry, and the keeper reviews the match in the
preview. The import publishes the first version of a new template through report_templates, so it
passes every check the editor's version passes, and it is refused whole. The file's SHA-256 and the
source it names are kept in that version's reason, with the keeper's note.
"""

import hashlib
import json
import unicodedata
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from core.models import Lab

from . import report_templates as templates
from . import services
from .models import CODE_MAX, CaseType, Procedure, ReportTemplate
from .permissions import require_catalog_keeper

FILE_FORMAT = "pl.report-template-file/1"
MAX_BYTES = 1024 * 1024
KEY_MAX = 64
LABORATORY_MAX = 160
EXPORTED_AT_MAX = 64
REFERENCE_NAME_MAX = 120
REVIEW_SECONDS = 60 * 60
SALT = "catalog.report-template-import"

UNREADABLE = "The file is not readable as a report template file. Save it as JSON in UTF-8."
EXPIRED = (
    "This preview has expired or could not be verified. Nothing was imported. Choose the file "
    "again."
)

TOP = ("format", "source", "template")
SOURCE = ("laboratory", "code", "version", "exported_at")
TEMPLATE = ("code", "name", "protocol_name", "edition", "case_types", "procedures", "sections")
REFERENCE = ("code", "name")
SECTION = ("key", "name", "items")
ITEM = ("key", "question", "kind", "required", "unit", "options", "condition")
OPTION = ("key", "label")
CONDITION = ("item_key", "option_key")

FIELD_LABELS = {
    "source": "Source",
    "template": "Template",
    "code": "Code",
    "name": "Name",
    "protocol_name": "Protocol name",
    "edition": "Edition",
    "case_types": "Case types",
    "procedures": "Procedures",
    "sections": "Sections",
}
PART_WORDS = {
    "name": "name",
    "key": "key",
    "items": "questions",
    "question": "wording",
    "kind": "answer type",
    "required": "required",
    "unit": "unit",
    "options": "options",
    "condition": "condition",
    "label": "label",
}


@dataclass(frozen=True)
class Source:
    """What the file says about where it came from. A file can be edited, so this is a claim."""

    laboratory: str
    code: str
    version: int
    exported_at: str


@dataclass(frozen=True)
class TemplateFile:
    text: str
    sha256: str
    source: Source
    template: dict


@dataclass(frozen=True)
class Preview:
    read: TemplateFile
    definition: templates.Definition

    @property
    def reviewed(self):
        return {
            "case_types": [[row.id, row.revision] for row in self.definition.case_types],
            "procedures": [[row.id, row.revision] for row in self.definition.procedures],
        }


# Export


def file_name(revision):
    return f"report-template-{revision.code}-version-{revision.sequence}.json"


def export_document(revision, *, laboratory="", exported_at=None):
    """The version as the file format holds it: scope by code and name, keys kept for conditions."""
    definition = templates.frozen_template(revision)
    exported_at = exported_at or timezone.now()

    def references(rows):
        return [{"code": row.code, "name": row.name} for row in rows]

    def item(row):
        return {
            "key": row.key,
            "question": row.question,
            "kind": str(row.kind),
            "required": row.required,
            "unit": row.unit,
            "options": [{"key": option.key, "label": option.label} for option in row.options],
            "condition": (
                {"item_key": row.condition.item_key, "option_key": row.condition.option_key}
                if row.condition
                else None
            ),
        }

    return {
        "format": FILE_FORMAT,
        "source": {
            "laboratory": laboratory,
            "code": definition.code,
            "version": revision.sequence,
            "exported_at": exported_at.isoformat(timespec="seconds"),
        },
        "template": {
            "code": definition.code,
            "name": definition.name,
            "protocol_name": definition.protocol_name,
            "edition": definition.edition,
            "case_types": references(definition.case_types),
            "procedures": references(definition.procedures),
            "sections": [
                {"key": section.key, "name": section.name, "items": list(map(item, section.items))}
                for section in definition.sections
            ],
        },
    }


def export_file(revision):
    """The file's bytes: indented UTF-8 JSON naming this laboratory as its source."""
    lab = Lab.objects.filter(pk=1).only("name").first()
    # One line the reader accepts, so the file reads back whatever the profile holds.
    laboratory = ""
    if lab:
        kept = "".join(char for char in lab.name if char.isspace() or _shown(char))
        laboratory = " ".join(kept.split())[:LABORATORY_MAX]
    document = export_document(revision, laboratory=laboratory)
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


# Reading a file


def _unique_keys(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError(key)
        document[key] = value
    return document


def _refuse_constant(name):
    raise ValueError(name)


def _where(path):
    """A location in the file in the words of the editor: Section 2, question 1, unit."""
    if path == NON_FIELD_ERRORS:
        return ""
    head, *rest = path.split(".")
    if head != "sections" or not rest:
        return FIELD_LABELS.get(head, head)
    words = [f"Section {int(rest[0]) + 1}"]
    rest = rest[1:]
    while rest:
        if rest[0] in ("items", "options") and len(rest) > 1 and rest[1].isdigit():
            noun = "question" if rest[0] == "items" else "option"
            words.append(f"{noun} {int(rest[1]) + 1}")
            rest = rest[2:]
        else:
            words.append(PART_WORDS.get(rest[0], rest[0]))
            rest = rest[1:]
    return ", ".join(words)


def _shape(value, path, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        where = _where(path) if path else "The file"
        raise ValidationError(
            f"{where}: give exactly these entries: {', '.join(keys)}.", code="shape"
        )
    return value


def _list(value, path):
    if not isinstance(value, list):
        raise ValidationError(f"{_where(path)}: give a list.", code="shape")
    return value


# Embeddings, overrides and isolates can reorder how the rest of a line reads. Joiners and other
# format characters stay allowed in names: Persian and Indic words need them.
DIRECTION_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
REFUSED = ("Cc", "Zl", "Zp", "Cs")


def _shown(char):
    return char not in DIRECTION_CONTROLS and unicodedata.category(char) not in REFUSED


def _one_line(value, limit, *, required=False, code=False):
    """Text on one line the database and a page can hold: no control, separator or unpaired
    surrogate character and no direction control. A code also has no format character."""
    return (
        isinstance(value, str)
        and len(value.strip()) <= limit
        and not (required and not value.strip())
        and all(
            _shown(char) and not (code and unicodedata.category(char) == "Cf") for char in value
        )
    )


def _line(value, path, limit, *, required=False, code=False):
    """A single line of text from the file's source, which goes into the version's reason."""
    if not _one_line(value, limit, required=required, code=code):
        raise ValidationError(
            f"Source {path}: give one line of text of at most {limit} characters.", code="shape"
        )
    return value.strip()


def _source(value):
    source = _shape(value, "source", SOURCE)
    version = source["version"]
    if isinstance(version, bool) or not isinstance(version, int) or not 0 < version < 2**31:
        raise ValidationError("Source version: give a whole number from 1.", code="shape")
    return Source(
        laboratory=_line(source["laboratory"], "laboratory", LABORATORY_MAX),
        code=_line(source["code"], "code", CODE_MAX, required=True, code=True),
        version=version,
        exported_at=_line(source["exported_at"], "exported_at", EXPORTED_AT_MAX, required=True),
    )


def _template(value):
    """Check the nesting and keys only. The values are checked as an editor's version is."""
    template = _shape(value, "template", TEMPLATE)
    if not _one_line(template["code"], CODE_MAX, required=True, code=True):
        raise ValidationError(f"Code: give one line of text of at most {CODE_MAX} characters.")
    for name in ("case_types", "procedures"):
        for n, row in enumerate(_list(template[name], name), 1):
            _shape(row, name, REFERENCE)
            if not _one_line(row["code"], CODE_MAX, required=True, code=True) or not _one_line(
                row["name"], REFERENCE_NAME_MAX
            ):
                raise ValidationError(
                    f"{_where(name)}, entry {n}: give its code (at most {CODE_MAX} characters) "
                    f"and name (at most {REFERENCE_NAME_MAX}) as one line of text each."
                )
    keys = set()
    for n, section in enumerate(_list(template["sections"], "sections")):
        path = f"sections.{n}"
        _shape(section, path, SECTION)
        rows = [(path, section)]
        for j, item in enumerate(_list(section["items"], f"{path}.items")):
            item_path = f"{path}.items.{j}"
            _shape(item, item_path, ITEM)
            rows.append((item_path, item))
            for k, option in enumerate(_list(item["options"], f"{item_path}.options")):
                option_path = f"{item_path}.options.{k}"
                rows.append((option_path, _shape(option, option_path, OPTION)))
            if item["condition"] is not None:
                rule = _shape(item["condition"], f"{item_path}.condition", CONDITION)
                if not all(isinstance(rule[name], str) for name in CONDITION):
                    raise ValidationError(f"{_where(item_path + '.condition')}: give keys as text.")
        for row_path, row in rows:
            key = row["key"]
            if not isinstance(key, str) or not key or len(key) > KEY_MAX or key in keys:
                raise ValidationError(
                    f"{_where(row_path + '.key')}: give each section, question and option its own "
                    f"key of at most {KEY_MAX} characters."
                )
            keys.add(key)
    return template


def read_text(text, sha256):
    """Parse a file already decoded. Refuses a file whose nesting or keys differ from the format."""
    try:
        document = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_refuse_constant)
    except ValueError, RecursionError:
        raise ValidationError(UNREADABLE) from None
    _shape(document, "", TOP)
    if document["format"] != FILE_FORMAT:
        raise ValidationError(
            f"This installation reads report template files in the format {FILE_FORMAT}. Export "
            "the template again from a current installation."
        )
    return TemplateFile(
        text=text,
        sha256=sha256,
        source=_source(document["source"]),
        template=_template(document["template"]),
    )


def read_file(uploaded):
    """A Django UploadedFile as a TemplateFile, or a ValidationError naming what to correct."""
    if uploaded.size > MAX_BYTES:
        raise ValidationError(
            f"The file is larger than {MAX_BYTES // 1024} KB. A report template file is smaller."
        )
    raw = b"".join(uploaded.chunks())
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError(UNREADABLE) from None
    return read_text(text, hashlib.sha256(raw).hexdigest())


# Matching and importing


def _matches(model, rows, noun):
    """{id: revision} of the active entries whose codes the file names, or the problems."""
    codes = [services.normalise_code(row["code"]) for row in rows]
    found = {row.code: row for row in model.objects.filter(code__in=codes)}
    reviewed, problems = {}, []
    for code, row in zip(codes, rows, strict=True):
        entry = found.get(code)
        if entry is not None and entry.pk in reviewed:
            problems.append(f"The file lists {noun} {code} more than once.")
        elif entry is None or not entry.is_active:
            problems.append(
                f"No active {noun} here has the code {code or '(blank)'} "
                f"(the file calls it “{row['name']}”). Add or restore it, or change the file."
            )
        else:
            reviewed[entry.pk] = entry.revision
    return reviewed, problems


def _fields(template, case_types, procedures):
    """The editor's proposal. File keys become new keys; a condition follows its file keys."""
    keys = {}

    def renewed(key):
        keys[key] = templates.new_key()
        return keys[key]

    sections = []
    for section in template["sections"]:
        items = []
        for row in section["items"]:
            rule = row["condition"]
            condition = None
            if rule is not None:
                # An unknown or later key is refused by the editor's own check.
                condition = templates.Condition(
                    keys.get(rule["item_key"], ""), keys.get(rule["option_key"], "")
                )
            options = tuple(
                templates.Option(option["label"], renewed(option["key"]))
                for option in row["options"]
            )
            items.append(
                templates.Item(
                    question=row["question"],
                    kind=row["kind"],
                    required=row["required"],
                    unit=row["unit"],
                    options=options,
                    condition=condition,
                    key=renewed(row["key"]),
                )
            )
        sections.append(templates.Section(section["name"], tuple(items), renewed(section["key"])))
    return {
        "code": template["code"],
        "name": template["name"],
        "protocol_name": template["protocol_name"],
        "edition": template["edition"],
        "case_types": case_types,
        "procedures": procedures,
        "sections": tuple(sections),
    }


def _located(exc):
    """The editor's errors with their place in the file."""
    if not hasattr(exc, "error_dict"):
        return ValidationError(exc.messages)
    messages = []
    for path, errors in exc.message_dict.items():
        where = _where(path)
        messages.extend(f"{where}: {message}" if where else message for message in errors)
    return ValidationError(messages)


def _current_keeper(actor):
    require_catalog_keeper(actor)
    current = User.objects.filter(pk=actor.pk).first()
    if current is None:
        raise PermissionDenied
    require_catalog_keeper(current)


def preview_import(*, actor, read):
    """Match the scope by code and check the whole template without saving anything."""
    _current_keeper(actor)
    template = read.template
    case_types, problems = _matches(CaseType, template["case_types"], "case type")
    procedures, more = _matches(Procedure, template["procedures"], "procedure")
    problems += more
    if not template["case_types"]:
        problems.append("Case types: the file must name at least one case type.")
    code = template["code"]
    if (
        isinstance(code, str)
        and ReportTemplate.objects.filter(code=services.normalise_code(code)).exists()
    ):
        problems.append(
            f"A report template here already has the code {services.normalise_code(code)}. "
            "A file is imported only as a new template."
        )
    if problems:
        raise ValidationError(problems)
    try:
        definition = templates.preview_template(
            actor=actor, **_fields(template, case_types, procedures)
        )
    except ValidationError as exc:
        raise _located(exc) from None
    return Preview(read=read, definition=definition)


def sign(actor, preview):
    """The reviewed file and scope, for the import that follows this preview."""
    return signing.dumps(
        {"text": preview.read.text, "sha256": preview.read.sha256, **preview.reviewed},
        salt=f"{SALT}:{actor.pk}",
        compress=True,
    )


def unsign(actor, token):
    """The file and the scope its preview showed, or a ValidationError if either cannot be
    trusted. Signed content is read again with the same checks."""
    try:
        signed = signing.loads(token, salt=f"{SALT}:{actor.pk}", max_age=REVIEW_SECONDS)
        read = read_text(signed["text"], signed["sha256"])
        reviewed = {
            name: {int(pk): int(revision) for pk, revision in signed[name]}
            for name in ("case_types", "procedures")
        }
    except signing.BadSignature, KeyError, TypeError, ValueError:
        raise ValidationError(EXPIRED) from None
    return read, reviewed


def import_reason(read, note=""):
    """Where the version came from, as the file gives it, then the keeper's note."""
    source = read.source
    origin = f" at {source.laboratory}" if source.laboratory else ""
    reason = (
        f"Imported from a report template file with SHA-256 {read.sha256}. The file gives its "
        f"source as version {source.version} of {source.code}{origin}, exported "
        f"{source.exported_at}."
    )
    return f"{reason}\n{note}" if note else reason


def import_template(*, actor, read, case_types, procedures, note=""):
    """Publish the file as a new template's first version, with the scope its preview showed.

    report_templates.create_template holds the keeper, the reviewed case types and procedures and
    the new template in one transaction, so any change since the preview refuses the import.
    """
    note = services._optional_reason(note)
    try:
        return templates.create_template(
            actor=actor,
            reason=import_reason(read, note),
            **_fields(read.template, case_types, procedures),
        )
    except ValidationError as exc:
        raise _located(exc) from None
