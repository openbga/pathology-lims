"""Import and export of set-up records, one CSV file per kind (dataimport.kinds).

Preview and import do the same work: every row is saved through its service in one transaction.
The preview then rolls it back. The import keeps it only when every row was saved and the outcome
is exactly the one the preview showed; otherwise it saves nothing and the new outcome is reviewed
instead. The file travels between the two signed for the account that previewed it, and is not
stored. What each record's history keeps is the file's SHA-256, not its name, which may hold a
person's.

Order of locks: the acting account, the kind's own (`hold`: the organization directory, the
clinicians' identifiers or a catalog list), what the kind needs before its records
(`hold_related`), the records the file names in ascending id, then what each row's service takes.
"""

import hashlib
import json
from dataclasses import dataclass, field

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction

from accounts.acting import holding
from core.concurrency import at_read_committed

from . import csvfile
from .kinds import KEY

REVIEW_SECONDS = 60 * 60
SALT = "dataimport.review"
CONTENTION = {"40P01", "40001"}  # deadlock_detected, serialization_failure

EXPIRED = (
    "This preview has expired or could not be verified. Nothing was imported. Choose the file "
    "again."
)
MEANWHILE = (
    "Another change was saved at the same moment. Nothing was imported. Choose the file again."
)
DIFFERENT = (
    "The records changed after the preview, so nothing was imported. Review the file again below."
)
CREATE, UPDATE, SAME = "create", "update", "same"


@dataclass(frozen=True)
class File:
    text: str
    sha256: str


@dataclass
class Row:
    line: int
    cells: dict = field(default_factory=dict)
    label: str = ""
    found: int | None = None  # the id of the record the row is about
    revision: int | None = None
    action: str = ""
    changes: list = field(default_factory=list)  # (column, before, after) as shown
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)


@dataclass
class Plan:
    kind: object
    file: File
    rows: list

    @property
    def failed(self):
        return [row for row in self.rows if row.errors]

    def count(self, action):
        return sum(row.action == action and not row.errors for row in self.rows)

    @property
    def created(self):
        return self.count(CREATE)

    @property
    def updated(self):
        return self.count(UPDATE)

    @property
    def unchanged(self):
        return self.count(SAME)

    @property
    def changes_anything(self):
        return bool(self.created or self.updated)

    @property
    def shown(self):
        """The rows to review: refused ones first, then those with a warning. An unchanged row
        is only counted."""
        rows = [row for row in self.rows if row.errors or row.action != SAME]
        return sorted(rows, key=lambda row: (not row.errors, not row.warnings, row.line))

    @property
    def outcome(self):
        """What the preview showed, for the import to compare with its own."""
        facts = [
            [row.line, row.action, row.found, row.revision, row.changes, row.warnings]
            for row in self.rows
        ]
        text = json.dumps([self.kind.slug, self.file.sha256, facts])
        return hashlib.sha256(text.encode()).hexdigest()


class Refused(Exception):
    """An import that saved nothing, with the plan to review instead."""

    def __init__(self, plan, message):
        super().__init__(message)
        self.plan, self.message = plan, message


# Reading a file


def read_upload(uploaded):
    """A Django UploadedFile as a File, or a ValidationError."""
    if uploaded.size > csvfile.MAX_BYTES:
        raise ValidationError(f"The file is larger than {csvfile.MAX_BYTES // 1024} KB. Split it.")
    raw = b"".join(uploaded.chunks())
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("Save the file as CSV in UTF-8 and choose it again.") from None
    return File(text, hashlib.sha256(raw).hexdigest())


def _rows(kind, file):
    """The file's rows with each cell in its canonical form, and what is wrong with them."""
    columns = {column.name: column for column in kind.columns}
    keys = [column.name for column in kind.columns if column.need == KEY]
    rows, first, by_record, values = [], {}, {}, 0
    for line, cells in csvfile.read(file.text, columns=list(columns), keys=keys):
        row = Row(line)
        rows.append(row)
        if cells is None:
            row.errors.append("This row has another number of cells than the first row.")
            continue
        for name, text in cells.items():
            try:
                row.cells[name] = columns[name].read(text)
            except ValidationError as exc:
                row.errors += [f"{name}: {message}" for message in exc.messages]
        row.errors += [f"{name}: Give a value." for name in keys if row.cells.get(name) in ("", [])]
        values += sum(len(cell) for cell in row.cells.values() if isinstance(cell, list))
        if values > csvfile.MAX_VALUES:
            raise ValidationError(
                f"The file has more than {csvfile.MAX_VALUES:,} identifiers and account codes. "
                "Split it into smaller files."
            )
        if any(not row.cells.get(name) for name in keys):
            row.label = " ".join(cells[name] for name in keys)
            continue
        row.label = kind.label(row.cells)
        try:
            marks = kind.marks(row.cells)
            row.found = kind.find(row.cells)
        except ValidationError as exc:
            row.errors += exc.messages
            continue
        # Two rows are about one record when they find the same one, or when one is new and they
        # share a mark. Two records on file may share one: clinicians confirmed as different.
        same = [first[mark] for mark in marks if mark in first]
        same = [other for other in same if None in (other.found, row.found)]
        if row.found in by_record:
            same.append(by_record[row.found])
        if same:
            row.errors.append(
                f"Line {same[0].line} is about the same {kind.noun}. Give each one row."
            )
        for mark in marks:
            first.setdefault(mark, row)
        if row.found is not None:
            by_record.setdefault(row.found, row)
    return rows


# Saving the rows


def _changed(kind, record, cells):
    """({column: cell to save}, [(column, before, after)]) of a row about `record`, or about a new
    one (None)."""
    current = kind.cells(record) if record is not None else {}
    saving, shown, errors = {}, [], []
    for column in kind.columns:
        if column.name not in cells:
            continue
        cell, before = cells[column.name], current.get(column.name, "")
        if column.many:
            cell = kind.adds(column, cell, before or ())
            before = ""
            if not cell:
                continue
        elif record is not None and (
            column.need == KEY or column.same(cell, before) or (column.flag and not cell)
        ):
            continue
        try:
            column.check(cell)
        except ValidationError as exc:
            errors += exc.messages
            continue
        saving[column.name] = cell
        if cell or record is not None:
            if record is not None and not column.many:
                before = kind.prior(record, column, before)
            shown.append((column.name, before, kind.named(column, cell)))
    if errors:
        raise ValidationError(errors)
    return saving, shown


def _messages(kind, exc):
    """A service's refusal, naming the file's columns."""
    if not hasattr(exc, "error_dict"):
        return exc.messages
    names = {column.argument: column.name for column in kind.columns}
    names |= {"client": "account_codes", "scheme": "identifiers", "value": "identifiers"}
    return [
        f"{names[name]}: {message}" if name in names else message
        for name, messages in exc.message_dict.items()
        for message in messages
    ]


def _save(kind, actor, row, record, reason):
    try:
        with transaction.atomic():
            cells, row.changes = _changed(kind, record, row.cells)
            row.action = CREATE if record is None else UPDATE if cells else SAME
            if row.action == SAME:
                return
            doubt = kind.twin(row.cells) if record is None else kind.replaced(record, row.cells)
            if doubt:
                row.warnings.append(doubt)
            kind.save(actor, record, cells, reason)
    except ValidationError as exc:
        row.errors += _messages(kind, exc)


def _run(kind, actor, file, reason):
    """Save every row of the file in the caller's transaction and say what each did. The rows with
    an error saved nothing; the caller keeps the others only if there is none."""
    if not at_read_committed():
        raise RuntimeError("Records are imported only at READ COMMITTED.")
    kind.require(actor)
    source = f"Imported from a CSV file with SHA-256 {file.sha256}."
    with holding(actor) as current:
        if current is None:
            raise PermissionDenied("Your role does not permit this action.")
        kind.require(current)
        kind.hold()
        rows = _rows(kind, file)
        found = {row.found for row in rows if row.found is not None and not row.errors}
        found |= set(kind.hold_related([row.cells for row in rows if not row.errors]))
        held = kind.model.objects.select_for_update().filter(pk__in=found).order_by("pk")
        records = {record.pk: record for record in held}
        for row in rows:
            if row.errors:
                continue
            record = records.get(row.found)
            row.revision = record.revision if record else None
            note = source if record is None or not reason else f"{reason}\n{source}"
            _save(kind, current, row, record, note)
    return Plan(kind, file, rows)


def _contention(exc):
    if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
        raise exc
    return ValidationError(MEANWHILE)


def preview(kind, *, actor, file):
    """What importing the file would do, row by row. Saves nothing. Raises ValidationError for a
    file that cannot be read as this kind."""
    try:
        with transaction.atomic():
            plan = _run(kind, actor, file, "")
            transaction.set_rollback(True)
    except DatabaseError as exc:
        raise _contention(exc) from exc
    return plan


def import_file(kind, *, actor, file, outcome, reason=""):
    """Save the whole file when it still does what the preview with this `outcome` showed. Raises
    Refused, with nothing saved, when it does not. `reason` is required when a record that exists
    changes, and is kept in each one's history."""
    reason = (reason or "").strip()
    try:
        with transaction.atomic():
            plan = _run(kind, actor, file, reason)
            if plan.failed or plan.outcome != outcome:
                raise Refused(plan, DIFFERENT)
            if plan.updated and not reason:
                raise ValidationError({"reason": "A reason is required."})
    except DatabaseError as exc:
        raise _contention(exc) from exc
    return plan


# From the preview to the import


def sign(actor, plan):
    return signing.dumps(
        {
            "text": plan.file.text,
            "sha256": plan.file.sha256,
            "outcome": plan.outcome,
            "needs_reason": bool(plan.updated),
        },
        salt=f"{SALT}:{plan.kind.slug}:{actor.pk}",
        compress=True,
    )


def unsign(actor, kind, token):
    """(File, outcome, whether a reason is needed) of a preview this account made of this kind."""
    try:
        signed = signing.loads(token, salt=f"{SALT}:{kind.slug}:{actor.pk}", max_age=REVIEW_SECONDS)
    except signing.BadSignature:
        raise ValidationError(EXPIRED) from None
    return File(signed["text"], signed["sha256"]), signed["outcome"], signed["needs_reason"]


# Export


def _file_row(kind, record):
    return {
        name: csvfile.join_values(cell) if isinstance(cell, list) else cell
        for name, cell in kind.cells(record).items()
    }


def export_file(kind):
    """Every record of the kind that a file can name, active or not, in the import's columns."""
    records, _ = kind.records()
    return csvfile.write(
        [column.name for column in kind.columns], (_file_row(kind, record) for record in records)
    )


def example_file(kind):
    return csvfile.write([column.name for column in kind.columns], [kind.example])
