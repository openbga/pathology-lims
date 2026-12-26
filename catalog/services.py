"""Changes to the laboratory's reference lists: case types, procedures, fixatives, priorities,
deficiency reasons, amendment categories, remote sites, patient sex values, stains, marker results
and panels, and the clinical sections, specimen types and units that clinical tests name
(catalog.clinical_tests changes the tests).
Each change holds the acting account, checks its role, locks the record, rechecks its revision and
records an attributed audit event in the same transaction. Codes are fixed. Records can be retired.

Three lists mark one record: the default priority, the sex value that means unknown and the
default stain for new blocks. Marking another record moves the mark there (the record that had it
loses it in the same transaction, with its own audit event); the marked record cannot lose the
mark or be retired, so once a list has a marked record it keeps one.

Lock order inside this module: the acting account (accounts.acting.hold_actor), then, for
priorities, sex values and stains, the list's advisory lock (LIST_LOCKS), then the list's rows the
change writes, FOR UPDATE in ascending id: the record and, when the change moves the mark to it,
the record that holds the mark (update_stain moving the default locks both stains this way). A
stain's revision is written last, under the stain's row lock. A panel edit holds the panel
first, then all its proposed stains FOR SHARE in ascending id. No catalog change locks a case,
part, block or slide.

A caller in another app that names reference records (a case its case type and priority, a slide
or an order its stains) takes no list lock: after its acting account, it holds the reference rows
FOR SHARE BEFORE its case, parts, blocks and slides (step 5 of the case-work order that
cases/services.py states once accessioning is built), the lists in that order's kind order and
the records of one list in ascending id (several stains: jobs.locks.share_lock, which sorts the
ids). It then reads catalog.selectors.current_revision(stain) under that lock; revisions never
change, so they need no lock of their own. A change here then waits for the caller and a change
committed first is seen, and since both sides take one list's rows in ascending id and a change
here holds no row the caller takes later, the two never deadlock.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction

from accounts.acting import INT4, hold_actor
from core.audit import record_event, snapshot
from core.preferences import WRITABLE_ISOLATION
from jobs.locks import share_lock
from reports.models import AmendmentCategory, RemoteSite, ReportVersion
from requisitions.models import DeficiencyReason

from .models import (
    MARKER_FIELDS,
    CaseKind,
    CaseType,
    ClinicalSection,
    ClinicalTest,
    Fixative,
    GynecologyChoice,
    GynecologyChoiceRevision,
    MarkerChoice,
    MarkerChoiceRevision,
    MarkerPanel,
    MarkerPanelMember,
    MarkerPanelRevision,
    Priority,
    Procedure,
    ReferenceInterval,
    SexValue,
    SpecimenType,
    Stain,
    StainRevision,
    Unit,
)
from .permissions import require_catalog_keeper
from .revisions import checksum, content, freeze
from .selectors import offered_marker_choices, offered_marker_stains
from .usage import prefix_in_use

FIELDS = {
    AmendmentCategory: ("name", "is_active"),
    RemoteSite: ("name", "location", "is_active"),
    DeficiencyReason: ("name", "is_active"),
    CaseType: ("name", "kind", "prefix", "is_active"),
    Procedure: ("name", "is_active"),
    Fixative: ("name", "is_active"),
    Priority: ("name", "position", "is_default", "is_active"),
    SexValue: ("name", "position", "means_unknown", "is_active"),
    Stain: ("name", "kind", "needs_control", "note", *MARKER_FIELDS, "is_default", "is_active"),
    GynecologyChoice: (
        "kind",
        "wording",
        "position",
        "is_active",
        "is_negative",
        "allow_release",
        "requires_correlation",
        "is_unsatisfactory",
    ),
    MarkerChoice: ("name", "position", "is_active"),
    MarkerPanel: ("name", "is_active"),
    ClinicalSection: ("name", "is_active"),
    SpecimenType: ("name", "container", "is_active"),
    Unit: ("name", "symbol", "is_active"),
}
# Text fields saved without the spaces around them.
STRIPPED = {
    AmendmentCategory: ("name",),
    RemoteSite: ("name", "location"),
    DeficiencyReason: ("name",),
    CaseType: ("name", "prefix"),
    Procedure: ("name",),
    Fixative: ("name",),
    Priority: ("name",),
    SexValue: ("name",),
    Stain: ("name", "note", *MARKER_FIELDS),
    GynecologyChoice: ("wording",),
    MarkerChoice: ("name",),
    MarkerPanel: ("name",),
    ClinicalSection: ("name",),
    SpecimenType: ("name", "container"),
    Unit: ("name", "symbol"),
}
# The field that marks one record of the list, and what is said when it would be lost, when the
# marked record would be retired, and when a retired record would be marked.
MARKS = {
    Priority: (
        "is_default",
        "One priority stays the default. Mark another priority as the default instead.",
        "The default priority stays active. Mark another priority as the default first.",
        "A retired priority cannot be the default. Make it active to mark it.",
    ),
    SexValue: (
        "means_unknown",
        "One sex value stays the one that means unknown. Mark another value instead.",
        "The value that means unknown stays active. Mark another value as unknown first.",
        "A retired sex value cannot mean unknown. Make it active to mark it.",
    ),
    Stain: (
        "is_default",
        "One stain stays the default for new blocks. Mark another stain as the default instead.",
        "The default stain stays active. Mark another stain as the default first.",
        "A retired stain cannot be the default. Make it active to mark it.",
    ),
}
# The advisory lock of each marked list (PostgreSQL's two-key form; the first key is the
# catalog's own, as clients.services.DIRECTORY_LOCK is the organization directory's).
LIST_LOCKS = {Priority: (19571, 1), SexValue: (19571, 2), Stain: (19571, 3)}
NOUNS = {
    AmendmentCategory: "amendment category",
    RemoteSite: "remote site",
    DeficiencyReason: "deficiency reason",
    CaseType: "case type",
    Procedure: "procedure",
    Fixative: "fixative",
    Priority: "priority",
    SexValue: "sex value",
    Stain: "stain",
    GynecologyChoice: "gynecologic choice",
    MarkerChoice: "marker result",
    MarkerPanel: "marker panel",
    ClinicalSection: "clinical section",
    SpecimenType: "specimen type",
    Unit: "unit",
    ClinicalTest: "clinical test",
}
CHANGED = {
    model: f"This {noun} changed. Reload and review the current record."
    for model, noun in NOUNS.items()
}
NO_CHANGE = "Change at least one detail before saving."
CODE_FIXED = "A code never changes once saved."
PREFIX_FIXED = "This prefix is on cases already, so it never changes now."
SIGNED_KIND_FIXED = (
    "A case of this type has a signed report. Create a new case type to switch between "
    "Surgical pathology and Consultation."
)
CONSULTATION_FIXED = (
    "This type has a consultation with outside material. Create a new type for Surgical pathology."
)
CYTOLOGY_FIXED = (
    "Cases already use this type. Create a new case type to switch to or from "
    "non-gynecologic cytology."
)
GYNECOLOGY_FIXED = (
    "Cases already use this type. Create a new case type to switch to or from gynecologic cytology."
)
CLINICAL_FIXED = (
    "Cases already use this type. Create a new case type to switch to or from clinical pathology."
)
SEX_IN_INTERVAL = (
    "Active reference intervals of clinical tests are for this sex value. Retire them first."
)
# The kinds a used case type never switches to or from, in the order their messages are given.
KIND_FIXED = {
    CaseKind.CLINICAL: CLINICAL_FIXED,
    CaseKind.GYN_CYTOLOGY: GYNECOLOGY_FIXED,
    CaseKind.NONGYN_CYTOLOGY: CYTOLOGY_FIXED,
}
SYMBOL_FIXED = "A symbol never changes once saved. Retire this unit and add another."
CHANGED_MEANWHILE = "Another change was saved meanwhile. Review the record and save again."


def normalise_code(value):
    """A code or a prefix as it is stored: surrounding spaces removed, letters as capitals."""
    return (value or "").strip().upper()


def _reason(reason):
    reason = _optional_reason(reason)
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


NUL = "Remove the null character: text here cannot hold one."
UNSAVABLE = "Remove the character that is not valid text (an unpaired surrogate)."


def _text(name, value):
    """`value` as text the database can hold: a string, without a null character, and encodable
    as UTF-8 (no unpaired surrogate). The one check for every text argument of the services; a
    page cannot send either, so only a direct caller meets the refusal."""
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
    if reason is None:
        return ""
    return _text("reason", reason).strip()


def _strip(obj):
    for name in STRIPPED[type(obj)]:
        setattr(obj, name, (getattr(obj, name) or "").strip())
    if isinstance(obj, CaseType):
        obj.prefix = obj.prefix.upper()


def _writable():
    """Refuse a change at an isolation stricter than READ COMMITTED, where a locked read comes from
    a snapshot older than the lock (core.preferences.WRITABLE_ISOLATION)."""
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        if cursor.fetchone()[0] not in WRITABLE_ISOLATION:
            raise RuntimeError("Reference lists are changed only at READ COMMITTED.")


def _held_keeper(actor):
    """The acting account held until the transaction ends, and its role checked again on that
    reading: a role taken away while the change waited for it refuses the change."""
    require_catalog_keeper(actor)  # who asks, before anything is locked
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_catalog_keeper(current)
    return current


def hold_list(model):
    if model in LIST_LOCKS:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(LIST_LOCKS[model]))


def _save_unique(obj):
    """Save `obj`; a unique value taken by another change meanwhile is refused with the
    constraint's own message, as the form's validation would refuse it, not as a database
    error."""
    try:
        with transaction.atomic():
            obj.save()
    except IntegrityError as error:
        name = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
        for constraint in type(obj)._meta.constraints:
            if name is not None and constraint.name == name:
                raise ValidationError(constraint.get_violation_error_message()) from error
        for field in type(obj)._meta.fields:
            if field.unique and name is not None and name.endswith(f"_{field.name}_key"):
                raise ValidationError({field.name: field.error_messages["unique"]}) from error
        raise


def _move_mark(actor, obj, reason):
    """Before `obj` is saved with its list's mark: take the mark from the record that holds it,
    locked now (the list lock is held, so no other change moves it meanwhile), with its own audit
    event."""
    field = MARKS[type(obj)][0]
    holders = (
        type(obj)
        .objects.select_for_update()
        .filter(**{field: True})
        .exclude(pk=obj.pk)
        .order_by("pk")
    )
    for holder in holders:
        before = snapshot(holder)
        setattr(holder, field, False)
        holder.revision += 1
        holder.save()
        record_event(
            actor=actor,
            action=f"{type(obj)._meta.model_name}.updated",
            obj=holder,
            before=before,
            after=snapshot(holder),
            reason=reason or f"Marked {obj.name} instead.",
        )


def _check_mark(obj, before):
    """The marked record keeps its mark and stays active."""
    if type(obj) not in MARKS:
        return
    field, lost, retired, inactive = MARKS[type(obj)]
    if before.get(field) and not getattr(obj, field):
        raise ValidationError({field: lost})
    if getattr(obj, field) and not obj.is_active:
        raise ValidationError({"is_active": retired} if before.get(field) else {field: inactive})


def _record_change(actor, obj, reason, *, before=None, members=None):
    after = snapshot(obj)
    if members is not None:
        after["members"] = members
    event = record_event(
        actor=actor,
        action=f"{obj._meta.model_name}.{'updated' if before else 'created'}",
        obj=obj,
        before=before,
        after=after,
        reason=reason,
    )
    if isinstance(obj, (GynecologyChoice, MarkerChoice, MarkerPanel)):
        # Use the audit's database time so history and the immutable selection agree exactly.
        fields = {
            "sequence": obj.revision,
            "code": obj.code,
            "is_active": obj.is_active,
            "created_by": actor,
            "created_at": event.occurred_at,
            "reason": reason,
            "audit_event": event,
        }
        if isinstance(obj, GynecologyChoice):
            GynecologyChoiceRevision.objects.create(
                choice=obj,
                kind=obj.kind,
                wording=obj.wording,
                position=obj.position,
                is_negative=obj.is_negative,
                allow_release=obj.allow_release,
                requires_correlation=obj.requires_correlation,
                is_unsatisfactory=obj.is_unsatisfactory,
                **fields,
            )
        elif isinstance(obj, MarkerChoice):
            MarkerChoiceRevision.objects.create(
                choice=obj, name=obj.name, position=obj.position, **fields
            )
        else:
            revision = MarkerPanelRevision.objects.create(
                panel=obj, name=obj.name, member_count=len(members), **fields
            )
            MarkerPanelMember.objects.bulk_create(
                MarkerPanelMember(panel_revision=revision, position=position, **member)
                for position, member in enumerate(members, start=1)
            )


def _create(model, actor, values, reason, *, member_revision_ids=None, expected_retirements=None):
    reason = _optional_reason(reason)
    hold_list(model)
    obj = model(**values)
    obj.code = normalise_code(obj.code)
    _strip(obj)
    obj.full_clean(validate_constraints=False)
    obj.validate_constraints(exclude=_mark_fields(model))
    _check_mark(obj, {})
    if model in MARKS and getattr(obj, MARKS[model][0]):
        _move_mark(actor, obj, reason)
    _save_unique(obj)
    members = None
    if model is MarkerPanel:
        members = _panel_roster(member_revision_ids, expected_retirements)
    _record_change(actor, obj, reason, members=members)
    return obj


def _mark_fields(model):
    """The mark is moved, not refused, so its uniqueness is not a validation error."""
    return [MARKS[model][0]] if model in MARKS else None


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _record_id(model, value):
    """A record given at the boundary: an instance of `model` (saved) or its id as a positive
    whole number; anything else is an ordinary refusal, never a server error."""
    if isinstance(value, model) and value.pk is not None:
        return value.pk
    if _whole(value) and value > 0:
        return value
    raise ValidationError(f"Choose an entry from the {NOUNS[model]} list.")


def _expected_revision(value):
    if _whole(value) and value > 0:
        return value
    raise ValidationError("The form's revision is not readable. Reload the record and save again.")


def _lock_rows(model, pk, data):
    """Lock the record and, when `data` marks it, the record that holds the list's mark, in
    ascending id (the module's lock order). The list lock is held, so the holder read here is the
    holder `_move_mark` takes the mark from. Returns the locked rows by id."""
    ids = [pk]
    if model in MARKS and data.get(MARKS[model][0]) is True:
        field = MARKS[model][0]
        ids += model.objects.filter(**{field: True}).exclude(pk=pk).values_list("pk", flat=True)
    rows = model.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    return {row.pk: row for row in rows}


def _update(
    model,
    actor,
    pk,
    expected_revision,
    data,
    reason,
    check=None,
    *,
    member_revision_ids=None,
    expected_retirements=None,
):
    """Lock the record, recheck its revision, apply `data` to the model's FIELDS, refuse a code
    change and a save that changes nothing, then save and audit. `check(obj, before)` decides
    anything that depends on the record as locked."""
    pk = _record_id(model, pk)
    expected_revision = _expected_revision(expected_revision)
    hold_list(model)
    obj = _lock_rows(model, pk, data).get(pk)
    if obj is None or obj.revision != expected_revision:
        raise ValidationError(CHANGED[model])
    if "code" in data and normalise_code(data["code"]) != obj.code:
        raise ValidationError({"code": CODE_FIXED})
    before = snapshot(obj)
    for name in FIELDS[model]:
        if name in data:
            setattr(obj, name, data[name])
    _strip(obj)
    obj.full_clean(validate_constraints=False)
    obj.validate_constraints(exclude=_mark_fields(model))
    after = snapshot(obj)
    members = None
    if model is MarkerPanel:
        before["members"] = _saved_members(obj.pk, obj.revision)
        members = _panel_roster(
            member_revision_ids,
            expected_retirements,
            previous=before["members"],
            active=obj.is_active,
        )
        after["members"] = members
    if after == before:
        raise ValidationError(NO_CHANGE)
    _check_mark(obj, before)
    if check is not None:
        check(obj, before)
    if model in MARKS and getattr(obj, MARKS[model][0]) and not before[MARKS[model][0]]:
        _move_mark(actor, obj, reason)
    obj.revision += 1
    if model is Stain and before["is_active"] and not obj.is_active:
        obj.retirements += 1
    _save_unique(obj)
    _record_change(actor, obj, reason, before=before, members=members)
    return obj


def _flag(value, name):
    """A flag as given at the service boundary: a real boolean, never a truthy string."""
    if not isinstance(value, bool):
        raise ValidationError({name: "Give yes or no."})
    return value


def _position(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({"position": "Give a whole number."})
    return value


TEXT = (
    "code",
    "name",
    "location",
    "wording",
    "kind",
    "prefix",
    "note",
    "container",
    "symbol",
    *MARKER_FIELDS,
)


def _typed(model, data):
    """`data` with its text, flags and numbers checked (rule: arguments are typed at the
    boundary), so a wrong type is a validation error, never a server error."""
    for name in TEXT:
        if name in data:
            _text(name, data[name])
    for name in (
        "is_active",
        "is_default",
        "means_unknown",
        "needs_control",
        "is_negative",
        "allow_release",
        "requires_correlation",
    ):
        if name in data:
            _flag(data[name], name)
    if "position" in data:
        _position(data["position"])
    unknown = set(data) - set(FIELDS[model]) - {"code"}
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    return data


# Case types


def _has_signed_case(case_type_id):
    # Pair with the shared lock on original issue in cytology.0009. Read after
    # waiting, without taking any case or report row locks from the catalog.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(19628, %s)", [case_type_id % INT4])
    return ReportVersion.objects.filter(
        report__case__case_type_id=case_type_id, sequence=1
    ).exists()


@transaction.atomic
def create_case_type(*, actor, code, name, kind, prefix, reason=""):
    actor = _held_keeper(actor)
    values = _typed(CaseType, {"code": code, "name": name, "kind": kind, "prefix": prefix})
    return _create(CaseType, actor, values, reason)


@transaction.atomic
def update_case_type(*, actor, case_type_id, expected_revision, reason, **data):
    """Keep the type's recorded route and the kind of every signed case."""
    from consultations.models import Consultation
    from intraoperative.models import Entry

    require_catalog_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(CaseType, data)

    def check(case_type, before):
        changes_prefix = case_type.prefix != before["prefix"]
        kinds = {before["kind"], case_type.kind}
        fixed = next((kind for kind in KIND_FIXED if len(kinds) > 1 and kind in kinds), None)
        if (changes_prefix or fixed) and prefix_in_use(case_type.pk):
            if changes_prefix:
                raise ValidationError({"prefix": PREFIX_FIXED})
            raise ValidationError({"kind": KIND_FIXED[fixed]})
        if kinds == {CaseKind.SURGICAL, CaseKind.CONSULTATION}:
            if _has_signed_case(case_type.pk):
                raise ValidationError({"kind": SIGNED_KIND_FIXED})
            if Consultation.objects.filter(case__case_type_id=case_type.pk).exists():
                raise ValidationError({"kind": CONSULTATION_FIXED})
            if Entry.objects.filter(case__case_type_id=case_type.pk).exists():
                raise ValidationError(
                    {"kind": "This type has an intraoperative consultation. Create a new type."}
                )

    return _update(CaseType, actor, case_type_id, expected_revision, data, reason, check)


# Procedures and fixatives


@transaction.atomic
def create_procedure(*, actor, code, name, reason=""):
    actor = _held_keeper(actor)
    return _create(Procedure, actor, _typed(Procedure, {"code": code, "name": name}), reason)


@transaction.atomic
def update_procedure(*, actor, procedure_id, expected_revision, reason, **data):
    """Change a procedure's name or status. Its code never changes."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(Procedure, data)
    return _update(Procedure, actor, procedure_id, expected_revision, data, reason)


@transaction.atomic
def create_fixative(*, actor, code, name, reason=""):
    actor = _held_keeper(actor)
    return _create(Fixative, actor, _typed(Fixative, {"code": code, "name": name}), reason)


@transaction.atomic
def update_fixative(*, actor, fixative_id, expected_revision, reason, **data):
    """Change a fixative's name or status. Its code never changes."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(Fixative, data)
    return _update(Fixative, actor, fixative_id, expected_revision, data, reason)


# Priorities and sex values: lists with one marked record


@transaction.atomic
def create_priority(*, actor, code, name, position=0, is_default=False, reason=""):
    """Add a priority. Marked as the default, it takes the mark from the priority that had it."""
    actor = _held_keeper(actor)
    values = _typed(
        Priority, {"code": code, "name": name, "position": position, "is_default": is_default}
    )
    return _create(Priority, actor, values, reason)


@transaction.atomic
def update_priority(*, actor, priority_id, expected_revision, reason, **data):
    """Change a priority's name, order, default mark or status. Its code never changes. Marking it
    the default takes the mark from the priority that had it; the default cannot be unmarked or
    retired."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(Priority, data)
    return _update(Priority, actor, priority_id, expected_revision, data, reason)


@transaction.atomic
def create_sex_value(*, actor, code, name, position=0, means_unknown=False, reason=""):
    """Add a sex value. Marked as meaning unknown, it takes the mark from the value that had it."""
    actor = _held_keeper(actor)
    values = _typed(
        SexValue,
        {"code": code, "name": name, "position": position, "means_unknown": means_unknown},
    )
    return _create(SexValue, actor, values, reason)


@transaction.atomic
def update_sex_value(*, actor, sex_value_id, expected_revision, reason, **data):
    """Change a sex value's name, order, unknown mark or status. Its code never changes. The value
    that means unknown cannot lose the mark except to another value, and cannot be retired."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(SexValue, data)

    def check(obj, before):
        # An interval is added holding its sex value FOR SHARE, so none is added meanwhile.
        if obj.means_unknown and not before["means_unknown"]:
            if ReferenceInterval.objects.filter(sex=obj, is_active=True).exists():
                raise ValidationError({"means_unknown": SEX_IN_INTERVAL})

    return _update(SexValue, actor, sex_value_id, expected_revision, data, reason, check)


# The stain and procedure catalog: every change of what a stain is writes a numbered revision
# (catalog.revisions), under the stain's row lock, in the change's transaction.


@transaction.atomic
def create_stain(
    *,
    actor,
    code,
    name,
    kind,
    needs_control=False,
    note="",
    clone="",
    supplier="",
    protocol_note="",
    is_default=False,
    reason="",
):
    """Add a stain with its first revision. Marked as the default, it takes the mark from the
    stain that had it."""
    actor = _held_keeper(actor)
    values = _typed(
        Stain,
        {
            "code": code,
            "name": name,
            "kind": kind,
            "needs_control": needs_control,
            "note": note,
            "clone": clone,
            "supplier": supplier,
            "protocol_note": protocol_note,
            "is_default": is_default,
        },
    )
    stain = _create(Stain, actor, values, reason)
    freeze(stain, actor=actor, reason=_optional_reason(reason))
    return stain


@transaction.atomic
def update_stain(*, actor, stain_id, expected_revision, reason, **data):
    """Change a stain's name, kind, control slide, note, default mark or status. Its code never
    changes. A change of what it is writes its next revision; retiring it or moving the default
    mark writes none. The default stain cannot be unmarked or retired."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(Stain, data)
    stain = _update(Stain, actor, stain_id, expected_revision, data, reason)
    freeze(stain, actor=actor, reason=reason)
    return stain


@transaction.atomic
def create_reason(*, actor, code, name, reason=""):
    """Add client-visible wording for a requisition deficiency."""
    actor = _held_keeper(actor)
    values = _typed(DeficiencyReason, {"code": code, "name": name})
    return _create(DeficiencyReason, actor, values, reason)


@transaction.atomic
def update_reason(*, actor, reason_id, expected_revision, reason, **data):
    """Rename, retire or restore a deficiency reason. Existing records keep their wording."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(DeficiencyReason, data)
    return _update(DeficiencyReason, actor, reason_id, expected_revision, data, reason)


@transaction.atomic
def create_amendment_category(*, actor, code, name, reason=""):
    """Add a client-visible category for amended reports."""
    actor = _held_keeper(actor)
    values = _typed(AmendmentCategory, {"code": code, "name": name})
    return _create(AmendmentCategory, actor, values, reason)


@transaction.atomic
def update_amendment_category(*, actor, category_id, expected_revision, reason, **data):
    """Rename, retire or restore a category. PostgreSQL freezes each saved revision."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(AmendmentCategory, data)
    return _update(AmendmentCategory, actor, category_id, expected_revision, data, reason)


@transaction.atomic
def create_remote_site(*, actor, code, name, location, reason=""):
    """Add a place away from the laboratory where people review reports before signing them."""
    actor = _held_keeper(actor)
    values = _typed(RemoteSite, {"code": code, "name": name, "location": location})
    return _create(RemoteSite, actor, values, reason)


@transaction.atomic
def update_remote_site(*, actor, site_id, expected_revision, reason, **data):
    """Rename, retire or restore a remote site, or correct its location. Reports keep its code."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(RemoteSite, data)
    return _update(RemoteSite, actor, site_id, expected_revision, data, reason)


# Clinical sections, specimen types and units


@transaction.atomic
def create_clinical_section(*, actor, code, name, reason=""):
    actor = _held_keeper(actor)
    values = _typed(ClinicalSection, {"code": code, "name": name})
    return _create(ClinicalSection, actor, values, reason)


@transaction.atomic
def update_clinical_section(*, actor, section_id, expected_revision, reason, **data):
    """Rename, retire or restore a section. Saved test versions keep the name they had."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(ClinicalSection, data)
    return _update(ClinicalSection, actor, section_id, expected_revision, data, reason)


@transaction.atomic
def create_specimen_type(*, actor, code, name, container="", reason=""):
    actor = _held_keeper(actor)
    values = _typed(SpecimenType, {"code": code, "name": name, "container": container})
    return _create(SpecimenType, actor, values, reason)


@transaction.atomic
def update_specimen_type(*, actor, specimen_type_id, expected_revision, reason, **data):
    """Change a specimen type's name, container or status. Saved test versions keep theirs."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(SpecimenType, data)
    return _update(SpecimenType, actor, specimen_type_id, expected_revision, data, reason)


@transaction.atomic
def create_unit(*, actor, code, name, symbol, reason=""):
    actor = _held_keeper(actor)
    values = _typed(Unit, {"code": code, "name": name, "symbol": symbol})
    return _create(Unit, actor, values, reason)


@transaction.atomic
def update_unit(*, actor, unit_id, expected_revision, reason, **data):
    """Change a unit's name or status. Its symbol never changes, so a number keeps its meaning."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(Unit, data)

    def check(unit, before):
        if unit.symbol != before["symbol"]:
            raise ValidationError({"symbol": SYMBOL_FIXED})

    return _update(Unit, actor, unit_id, expected_revision, data, reason, check)


@transaction.atomic
def create_marker_choice(*, actor, code, name, position=0, reason=""):
    """Add the laboratory's own result wording."""
    actor = _held_keeper(actor)
    values = _typed(MarkerChoice, {"code": code, "name": name, "position": position})
    return _create(MarkerChoice, actor, values, reason)


@transaction.atomic
def update_marker_choice(*, actor, choice_id, expected_revision, reason, **data):
    """Rename, reorder, retire or restore a choice. Earlier results retain their wording."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(MarkerChoice, data)
    return _update(MarkerChoice, actor, choice_id, expected_revision, data, reason)


def _revision_id(value):
    return _whole(value) and 0 < value < 2**63


def _changed_selection():
    raise ValidationError(
        "The selection changed. Reload and review the current list.", code="changed"
    )


def hold_marker_choice(choice_revision_id, *, current=None):
    """Call after holding the authorized account and before the case lock.

    Recheck the result head under the case lock. Only its exact prior selection can be
    retained after a rename or retirement.
    """
    if choice_revision_id is None:
        return None
    _writable()
    if not _revision_id(choice_revision_id):
        _changed_selection()
    choice_id = (
        MarkerChoiceRevision.objects.filter(pk=choice_revision_id)
        .values_list("choice_id", flat=True)
        .first()
    )
    if not share_lock(MarkerChoice, [choice_id]):
        _changed_selection()
    if isinstance(current, MarkerChoiceRevision):
        current = current.pk
    revision = (
        offered_marker_choices(current if _revision_id(current) else None)
        .filter(pk=choice_revision_id)
        .first()
    )
    if revision is None:
        _changed_selection()
    return revision


def _hold_markers(ids):
    """Lock once by stain ID, then read the active revisions in the requested order."""
    stain_ids = StainRevision.objects.filter(pk__in=ids).values_list("stain_id", flat=True)
    if len(share_lock(Stain, stain_ids)) != len(ids):
        return None
    current = offered_marker_stains().select_related("stain").in_bulk(ids)
    if len(current) != len(ids):
        return None
    for row in current.values():
        if row.data != content(row.stain) or row.data_sha256 != checksum(row.data):
            return None
    return tuple(current[pk] for pk in ids)


def _saved_members(panel_id, sequence):
    return list(
        MarkerPanelMember.objects.filter(
            panel_revision__panel_id=panel_id, panel_revision__sequence=sequence
        ).values("stain_revision_id", "retirements")
    )


def _panel_roster(ids, expected_retirements, *, previous=(), active=True):
    """Retirement can keep a stale roster. A restored stain takes explicit review."""
    old = {row["stain_revision_id"]: row["retirements"] for row in previous}
    if ids is None:
        ids = list(old)
    if not isinstance(ids, (list, tuple)) or not ids or not all(_revision_id(pk) for pk in ids):
        raise ValidationError({"member_revision_ids": "Choose at least one marker from the list."})
    if len(set(ids)) != len(ids):
        raise ValidationError({"member_revision_ids": "Choose each marker only once."})
    if not active and list(ids) == list(old):
        return previous
    revisions = _hold_markers(ids)
    if revisions is None:
        raise ValidationError(
            {"member_revision_ids": "Choose the current revision of each active marker."}
        )
    counts = [row.retirements for row in revisions]
    # Direct creation can use the current list. An existing panel never silently accepts
    # a restoration, even if the stain's frozen content and revision key are unchanged.
    if expected_retirements is None:
        expected_retirements = [old.get(row.pk, row.retirements) for row in revisions]
    if (
        not isinstance(expected_retirements, (list, tuple))
        or not all(_whole(count) for count in expected_retirements)
        or list(expected_retirements) != counts
    ):
        raise ValidationError(
            {"member_revision_ids": "The marker list changed. Reload and review the panel."}
        )
    return [{"stain_revision_id": row.pk, "retirements": row.retirements} for row in revisions]


@transaction.atomic
def create_marker_panel(
    *, actor, code, name, member_revision_ids, expected_retirements=None, reason=""
):
    """Forms supply the displayed retirement counts in the same order as the revision IDs."""
    actor = _held_keeper(actor)
    values = _typed(MarkerPanel, {"code": code, "name": name})
    return _create(
        MarkerPanel,
        actor,
        values,
        reason,
        member_revision_ids=member_revision_ids,
        expected_retirements=expected_retirements,
    )


@transaction.atomic
def update_marker_panel(
    *,
    actor,
    panel_id,
    expected_revision,
    reason,
    member_revision_ids=None,
    expected_retirements=None,
    **data,
):
    """Save a new ordered membership, rename, retire or restore a panel."""
    require_catalog_keeper(actor)
    reason = _reason(reason)
    actor = _held_keeper(actor)
    data = _typed(MarkerPanel, data)
    return _update(
        MarkerPanel,
        actor,
        panel_id,
        expected_revision,
        data,
        reason,
        member_revision_ids=member_revision_ids,
        expected_retirements=expected_retirements,
    )


def hold_marker_panel(panel_revision_id):
    """After account and procedure, before case, hold a panel and all of its stains.

    The ordering service checks its caller's scope and authority. The returned revisions
    are immutable and in roster order, regardless of the order of the stain locks.
    """
    _writable()
    if not _revision_id(panel_revision_id):
        _changed_selection()
    panel_id = (
        MarkerPanelRevision.objects.filter(pk=panel_revision_id)
        .values_list("panel_id", flat=True)
        .first()
    )
    if not share_lock(MarkerPanel, [panel_id]):
        _changed_selection()
    revision = MarkerPanelRevision.objects.select_related("panel").get(pk=panel_revision_id)
    if not revision.panel.is_active or revision.panel.revision != revision.sequence:
        _changed_selection()
    members = _saved_members(panel_id, revision.sequence)
    if not members or len(members) != revision.member_count:
        _changed_selection()
    stains = _hold_markers([member["stain_revision_id"] for member in members])
    if stains is None or any(
        row.stain.retirements != member["retirements"]
        for row, member in zip(stains, members, strict=True)
    ):
        _changed_selection()
    return revision, stains
