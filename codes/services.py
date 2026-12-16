"""Changes to the laboratory's code systems: add one, correct or retire it, and load its concepts.

Each change holds the acting account, checks its role on that reading, locks the code system FOR
UPDATE, rechecks its revision and records an attributed audit event in the same transaction. A
load writes its ConceptLoad, the concepts it adds, changes, retires or restores, and one
ConceptChange for each, under the code system's row lock, so two loads of one code system run one
after the other and each reads the concepts the other left. Nothing here locks a row of another
app.
"""

import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from core.audit import record_event, snapshot
from core.preferences import WRITABLE_ISOLATION

from .loading import ReadFile, has_control
from .models import (
    CODE_MAX,
    DISPLAY_MAX,
    NOTE_MAX,
    VERSION_MAX,
    ChangeKind,
    CodeSystem,
    Concept,
    ConceptChange,
    ConceptLoad,
)
from .permissions import require_code_keeper

FIELDS = ("name", "address", "licence_note", "is_active")
CHANGED = "This code system changed. Reload and review the current record."
NO_CHANGE = "Change at least one detail before saving."
CHANGED_MEANWHILE = "Another change was saved meanwhile. Review the record and save again."
RETIRED = "This code system is retired. Make it active before loading concepts."
SAME_FILE = "This file gives the concepts already loaded for version {version}. Nothing was loaded."
NUL = "Remove the null character: text here cannot hold one."
UNSAVABLE = "Remove the character that is not valid text (an unpaired surrogate)."


def _text(name, value):
    """`value` as text the database can hold (catalog.services._text)."""
    if not isinstance(value, str):
        raise ValidationError({name: "Give text."})
    if "\x00" in value:
        raise ValidationError({name: NUL})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({name: UNSAVABLE}) from None
    return value


def _optional_reason(reason):
    return "" if reason is None else _text("reason", reason).strip()


def _reason(reason):
    reason = _optional_reason(reason)
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _writable():
    """Refuse a change at an isolation stricter than READ COMMITTED (core.preferences)."""
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        if cursor.fetchone()[0] not in WRITABLE_ISOLATION:
            raise RuntimeError("Code systems are changed only at READ COMMITTED.")


def _held_keeper(actor):
    """The acting account held until the transaction ends, its role checked again on that
    reading: a role taken away while the change waited refuses the change."""
    require_code_keeper(actor)
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_code_keeper(current)
    return current


def _typed(data):
    for name in ("name", "address", "licence_note"):
        if name in data:
            _text(name, data[name])
    if "is_active" in data and not isinstance(data["is_active"], bool):
        raise ValidationError({"is_active": "Give yes or no."})
    unknown = set(data) - set(FIELDS)
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    return data


def _strip(system):
    for name in ("name", "address", "licence_note"):
        setattr(system, name, (getattr(system, name) or "").strip())


def _save_unique(system):
    """Save; a unique value another change took meanwhile is refused with its own message."""
    try:
        with transaction.atomic():
            system.save()
    except IntegrityError as error:
        name = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
        for constraint in CodeSystem._meta.constraints:
            if name is not None and constraint.name == name:
                raise ValidationError(constraint.get_violation_error_message()) from error
        if name is not None and name.endswith("_address_key"):
            raise ValidationError(
                {"address": CodeSystem._meta.get_field("address").error_messages["unique"]}
            ) from error
        raise


def _locked(system_id, expected_revision):
    if isinstance(system_id, CodeSystem):
        system_id = system_id.pk
    if not _whole(system_id):
        raise ValidationError("Choose a code system from the list.")
    if not _whole(expected_revision):
        raise ValidationError(
            "The form's revision is not readable. Reload the record and try again."
        )
    system = CodeSystem.objects.select_for_update().filter(pk=system_id).first()
    if system is None or system.revision != expected_revision:
        raise ValidationError(CHANGED)
    return system


@transaction.atomic
def create_code_system(*, actor, name, address, licence_note, reason=""):
    """Add a code system, with no concepts until the first load."""
    actor = _held_keeper(actor)
    data = _typed({"name": name, "address": address, "licence_note": licence_note})
    reason = _optional_reason(reason)
    system = CodeSystem(**data)
    _strip(system)
    system.full_clean()
    _save_unique(system)
    record_event(
        actor=actor, action="codesystem.created", obj=system, after=snapshot(system), reason=reason
    )
    return system


@transaction.atomic
def update_code_system(*, actor, system_id, expected_revision, reason, **data):
    """Correct a code system's name, canonical address or licence note, or retire or restore
    it. Its concepts and loads stay as they are."""
    require_code_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(data)
    system = _locked(system_id, expected_revision)
    before = snapshot(system)
    for name, value in data.items():
        setattr(system, name, value)
    _strip(system)
    system.full_clean()
    if snapshot(system) == before:
        raise ValidationError(NO_CHANGE)
    system.revision += 1
    _save_unique(system)
    record_event(
        actor=actor,
        action="codesystem.updated",
        obj=system,
        before=before,
        after=snapshot(system),
        reason=reason,
    )
    return system


def _version(value):
    version = _text("version", value).strip()
    if not version:
        raise ValidationError({"version": "Give the version these concepts belong to."})
    if len(version) > VERSION_MAX:
        raise ValidationError({"version": f"Keep the version to {VERSION_MAX} characters."})
    return version


def _check_read(read):
    """`read` as codes.loading.read_concepts gives it: a caller that built one itself is refused
    with a validation error, never a database error."""
    if not isinstance(read, ReadFile) or not isinstance(read.concepts, dict) or not read.concepts:
        raise ValidationError({"file": "Choose a concept file."})
    if not isinstance(read.name, str) or not re.fullmatch(r"[0-9a-f]{64}", str(read.sha256)):
        raise ValidationError({"file": "The file's name or checksum is not readable."})
    for code, display in read.concepts.items():
        for value, limit in ((code, CODE_MAX), (display, DISPLAY_MAX)):
            if not isinstance(value, str) or not value or len(value) > limit or has_control(value):
                raise ValidationError({"file": f"The concept {str(code)[:CODE_MAX]} is not valid."})


# Rows of one UPDATE ... FROM (VALUES ...) when a load changes, restores or retires concepts.
UPDATE_BATCH = 1000


def _update_concepts(concepts, load):
    """Write the display text and status of `concepts` and name `load` as their last change: one
    joined UPDATE per batch, whose cost grows with the rows, unlike bulk_update's CASE."""
    table = Concept._meta.db_table
    for start in range(0, len(concepts), UPDATE_BATCH):
        batch = concepts[start : start + UPDATE_BATCH]
        rows = ", ".join(["(%s::bigint, %s::varchar, %s::boolean)"] * len(batch))
        params = [value for c in batch for value in (c.pk, c.display, c.is_active)]
        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} AS c SET display = v.display, is_active = v.is_active, "
                f"load_id = %s FROM (VALUES {rows}) AS v(id, display, is_active) WHERE c.id = v.id",
                [load.pk, *params],
            )


@transaction.atomic
def load_concepts(*, actor, system_id, expected_revision, version, read, reason=""):
    """Load `read` (a codes.loading.ReadFile: the complete list of `version`) into the code
    system. A new code is added; a code whose display text differs is changed; a retired code is
    restored; an active code the file leaves out is retired and kept. The code system's version
    becomes `version`. A file that changes nothing under the version already loaded is refused."""
    require_code_keeper(actor)
    version = _version(version)
    reason = _optional_reason(reason)
    if len(reason) > NOTE_MAX:
        raise ValidationError({"reason": f"Keep the note to {NOTE_MAX} characters."})
    _check_read(read)
    actor = _held_keeper(actor)
    system = _locked(system_id, expected_revision)
    if not system.is_active:
        raise ValidationError(RETIRED)
    current = {concept.code: concept for concept in system.concepts.all()}
    added = [code for code in read.concepts if code not in current]
    changed, restored, retired = [], [], []
    for code, concept in current.items():
        display = read.concepts.get(code)
        if display is None:
            if concept.is_active:
                retired.append(concept)
        elif not concept.is_active:
            restored.append(concept)
        elif concept.display != display:
            changed.append(concept)
    if not (added or changed or restored or retired) and version == system.version:
        raise ValidationError(SAME_FILE.format(version=version))
    last = system.loads.order_by("-sequence").values_list("sequence", flat=True).first() or 0
    load = ConceptLoad.objects.create(
        system=system,
        sequence=last + 1,
        version=version,
        file_name=read.name[:255],
        file_sha256=read.sha256,
        rows=len(read.concepts),
        added=len(added),
        changed=len(changed),
        retired=len(retired),
        restored=len(restored),
        reason=reason,
        loaded_at=timezone.now(),
        loaded_by=actor,
    )
    records = []
    new = Concept.objects.bulk_create(
        [
            Concept(system=system, code=code, display=read.concepts[code], load=load)
            for code in added
        ],
        batch_size=2000,
    )
    records += [
        ConceptChange(load=load, concept=c, kind=ChangeKind.ADDED, display_after=c.display)
        for c in new
    ]
    updated = []
    for kind, concepts in (
        (ChangeKind.CHANGED, changed),
        (ChangeKind.RESTORED, restored),
        (ChangeKind.RETIRED, retired),
    ):
        for concept in concepts:
            before = concept.display
            if kind != ChangeKind.RETIRED:
                concept.display = read.concepts[concept.code]
            concept.is_active = kind != ChangeKind.RETIRED
            concept.load = load
            updated.append(concept)
            records.append(
                ConceptChange(
                    load=load,
                    concept=concept,
                    kind=kind,
                    display_before=before,
                    display_after=concept.display,
                )
            )
    _update_concepts(updated, load)
    ConceptChange.objects.bulk_create(records, batch_size=2000)
    before = snapshot(system)
    system.version = version
    system.revision += 1
    system.save(update_fields=["version", "revision"])
    record_event(
        actor=actor,
        action="codesystem.loaded",
        obj=system,
        before=before,
        after={
            **snapshot(system),
            "load": load.sequence,
            "file_sha256": load.file_sha256,
            "rows": load.rows,
            "added": load.added,
            "changed": load.changed,
            "retired": load.retired,
            "restored": load.restored,
        },
        reason=reason,
    )
    return load
