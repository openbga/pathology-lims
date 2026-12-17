"""Coding a specimen part's site and a diagnosis draft with concepts the laboratory has loaded.

The text staff wrote (a part's site, a draft's diagnosis) stays the record; a coded value
(codes.models.CodedValue) sits beside it and keeps the code system's name and canonical address,
the version loaded, the code and the display text as they were when it was chosen. A later load
changes none of them. Only an active concept of an active code system is chosen. A coded value is
removed with a reason and kept.

Who codes what (codes.permissions): those who accession cases and the pathologists code a part's
site (SITE_CODER_ROLES); the case's pathologist codes a diagnosis draft, as they write it
(signout.diagnosis), against the revision the page showed. Both while the case is open: a
signed-out or cancelled case takes no coding (cases.services.refuse_closed).

Each change holds the acting account and checks its role on that reading, then locks the case and
the part it names (cases.services.lock_case_parts), so it runs after any change of the case's
parts, assignment or drafts already under way (each takes the case row first), and reads the
assignment and the draft under that lock. A new value then holds its code system's row FOR SHARE
(a load, codes.services.load_concepts, holds it FOR UPDATE) and reads the concept: one being
retired by a load in progress waits for that load and is refused once retired. A load never locks
a case, so the two lock orders do not cross. The change and its audit event commit together.

Patient information: none. A coded value names a concept, never the patient.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.roles import SIGN_OUT_CAPABILITY, has_capability
from cases.models import Case
from cases.services import CANCELLED, closed_stage, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from core.audit import record_event
from core.preferences import WRITABLE_ISOLATION
from jobs.locks import hold_group_names, share_lock
from signout.models import Assignment, Diagnosis
from signout.permissions import can_take, is_pathologist
from signout.selectors import pathologist_label

from .models import REASON_MAX, CodedValue, CodeSystem, Concept
from .permissions import require_site_coder

NOT_A_RECORD = "Choose a record from the list."
NO_CASE = "Choose a case you may open."
NOT_IN_CASE = "Choose a part of this case."
CLOSED = "This case is signed out: its codes no longer change."
NOT_ALLOWED = "Your role does not permit this action."
NOT_PATHOLOGIST = "Only an account that holds the Pathologist role codes a diagnosis."
NOT_ASSIGNED = "This case has no pathologist: only the case's pathologist codes its diagnosis."
NOT_YOURS = "This case is assigned to {person}: only the case's pathologist codes its diagnosis."
NO_DRAFT = "This diagnosis is not a draft of this case."
DRAFT_REMOVED = "This diagnosis was removed: it is no longer coded."
DRAFT_MOVED = (
    "This diagnosis was saved again after this page was drawn (now revision {now}). Nothing was "
    "saved; read it again and choose the code again."
)
NO_CONCEPT = "Choose an active concept of an active code system."
SITE_TWICE = "This part's site already has this code."
DIAGNOSIS_TWICE = "This diagnosis already has this code."
NO_VALUE = "This code is not one of this case's codes."
PART_REJECTED = "This part was rejected: it takes no new work, and its site is not coded."
NEEDS_SIGN_OUT = "Coding a diagnosis of this cytology case requires Can sign out cases."
ALREADY_REMOVED = "This code was removed already. Nothing was changed."
REASON_REQUIRED = "A reason is required."
REASON_TOO_LONG = f"Keep the reason to {REASON_MAX} characters."


def _writable():
    """Refuse a change at an isolation stricter than READ COMMITTED (core.preferences)."""
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        if cursor.fetchone()[0] not in WRITABLE_ISOLATION:
            raise RuntimeError("Codes are changed only at READ COMMITTED.")


def _pk(value, name):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _reason(value):
    if not isinstance(value, str):
        raise ValidationError({"reason": REASON_REQUIRED})
    value = value.strip()
    if not value:
        raise ValidationError({"reason": REASON_REQUIRED})
    if len(value) > REASON_MAX:
        raise ValidationError({"reason": REASON_TOO_LONG})
    if "\x00" in value:
        raise ValidationError({"reason": "Remove the null character: text here cannot hold one."})
    return value


def _held(actor, require):
    """The acting account held until the transaction ends, its role checked on that reading."""
    require(actor)
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    require(current)
    return current


def _require_pathologist(user):
    if not can_take(user):  # the Pathologist role held by the account itself (signout)
        raise PermissionDenied(NOT_PATHOLOGIST)


def _lock_case(current, case_id, part_ids):
    """The case locked (and the parts named, none for an empty list), or the refusal said as the
    coding pages say it."""
    try:
        case, _parts = lock_case_parts(actor=current, case_id=case_id, part_ids=part_ids)
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError({"part": NOT_IN_CASE}) from exc
        stage = closed_stage(exc)
        if stage == CANCELLED_STAGE:
            raise ValidationError(CANCELLED, code="cancelled") from exc
        if stage is not None:
            raise ValidationError(CLOSED, code="closed") from exc
        raise ValidationError(NO_CASE) from exc
    return case


def _check_case_pathologist(current, case_id):
    """Under the case lock: the role once more, held, and the case's current assignment is the
    acting pathologist's."""
    if not is_pathologist(hold_group_names(current.pk, mode="key share")):
        raise PermissionDenied(NOT_PATHOLOGIST)
    # A case on the cytology route is diagnosed only with Can sign out cases
    # (signout.permissions.may_diagnose): coding its diagnosis asks the same.
    if Case.objects.filter(pk=case_id, cytology_workflow__isnull=False).exists():
        if not has_capability(current, SIGN_OUT_CAPABILITY):
            raise PermissionDenied(NEEDS_SIGN_OUT)
    assignment = (
        Assignment.objects.filter(case_id=case_id, replaced_by__isnull=True)
        .select_related("pathologist")
        .first()
    )
    if assignment is None:
        raise ValidationError(NOT_ASSIGNED, code="not_assigned")
    if assignment.pathologist_id != current.pk:
        raise ValidationError(
            NOT_YOURS.format(person=pathologist_label(assignment.pathologist)), code="not_yours"
        )


def _concept(concept_id):
    """The concept, read with its code system held FOR SHARE: active, of an active code system."""
    system_id = Concept.objects.filter(pk=concept_id).values_list("system_id", flat=True).first()
    if system_id is None:
        raise ValidationError({"concept": NO_CONCEPT})
    share_lock(CodeSystem, [system_id])
    concept = Concept.objects.select_related("system").filter(pk=concept_id).first()
    if not concept.is_active or not concept.system.is_active:
        raise ValidationError({"concept": NO_CONCEPT})
    return concept


def _audited(value, target):
    return {
        "case": value.case_id,
        "target": target,
        "system": value.system_address,
        "version": value.version,
        "code": value.code,
        "display": value.display,
        "diagnosis_revision": value.diagnosis_revision,
    }


def _create(current, case_id, concept, twice, target, **where):
    value = CodedValue(
        case_id=case_id,
        concept=concept,
        system_name=concept.system.name,
        system_address=concept.system.address,
        version=concept.system.version,
        code=concept.code,
        display=concept.display,
        added_at=timezone.now(),
        added_by=current,
        **where,
    )
    try:
        with transaction.atomic():
            value.save()
    except IntegrityError as exc:
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if name in ("codedvalue_part_once", "codedvalue_diagnosis_once"):
            raise ValidationError({"concept": twice}) from exc
        raise
    record_event(actor=current, action="codedvalue.added", obj=value, after=_audited(value, target))
    return value


@transaction.atomic
def add_site_code(*, actor, case_id, part_id, concept_id):
    """Code the site of part `part_id` of case `case_id` with concept `concept_id`."""
    case_id, part_id = _pk(case_id, "case"), _pk(part_id, "part")
    concept_id = _pk(concept_id, "concept")
    current = _held(actor, require_site_coder)
    case = _lock_case(current, case_id, [part_id])
    from cases.models import Part

    # A rejected part is excluded from new work (requisitions.RejectedPart); its rejection is
    # recorded under the case lock.
    if Part.objects.filter(pk=part_id, rejection__isnull=False).exists():
        raise ValidationError({"part": PART_REJECTED})
    concept = _concept(concept_id)
    if CodedValue.objects.filter(part_id=part_id, concept=concept, removed_at=None).exists():
        raise ValidationError({"concept": SITE_TWICE})

    letter = Part.objects.filter(pk=part_id).values_list("designator", flat=True).first()
    return _create(current, case.pk, concept, SITE_TWICE, f"part {letter}", part_id=part_id)


@transaction.atomic
def add_diagnosis_code(*, actor, case_id, diagnosis_id, expected_revision, concept_id):
    """Code diagnosis draft `diagnosis_id` of case `case_id`, as it stands at revision
    `expected_revision` (the one the page showed), with concept `concept_id`."""
    case_id, diagnosis_id = _pk(case_id, "case"), _pk(diagnosis_id, "diagnosis")
    concept_id = _pk(concept_id, "concept")
    expected_revision = _pk(expected_revision, "expected_revision")
    current = _held(actor, _require_pathologist)
    case = _lock_case(current, case_id, [])  # the case row only: no part is changed
    _check_case_pathologist(current, case.pk)
    # Every change of a draft takes the case row first (signout.diagnosis): read under its lock.
    draft = Diagnosis.objects.filter(case_id=case.pk, pk=diagnosis_id).first()
    if draft is None:
        raise ValidationError(NO_DRAFT)
    if draft.removed_at is not None:
        raise ValidationError(DRAFT_REMOVED)
    if draft.revision != expected_revision:
        raise ValidationError(DRAFT_MOVED.format(now=draft.revision), code="moved")
    concept = _concept(concept_id)
    if CodedValue.objects.filter(diagnosis=draft, concept=concept, removed_at=None).exists():
        raise ValidationError({"concept": DIAGNOSIS_TWICE})
    return _create(
        current,
        case.pk,
        concept,
        DIAGNOSIS_TWICE,
        f"diagnosis {draft.pk}",
        diagnosis=draft,
        diagnosis_revision=draft.revision,
    )


@transaction.atomic
def remove_code(*, actor, case_id, value_id, reason):
    """Remove coded value `value_id` of case `case_id`, with a reason. A site's code is removed by
    those who code sites; a diagnosis's code by the case's pathologist."""
    case_id, value_id = _pk(case_id, "case"), _pk(value_id, "value")
    reason = _reason(reason)
    kind = (
        CodedValue.objects.filter(pk=value_id, case_id=case_id)
        .values("part_id", "diagnosis_id")
        .first()
    )
    if kind is None:
        raise ValidationError(NO_VALUE)
    site = kind["part_id"] is not None
    current = _held(actor, require_site_coder if site else _require_pathologist)
    case = _lock_case(current, case_id, [])  # the case row only: no part is changed
    if not site:
        _check_case_pathologist(current, case.pk)
        # A removed draft's codes code nothing any more (codes.models.CodedValue): kept as they
        # were. Every change of a draft takes the case row first: read under its lock.
        if Diagnosis.objects.filter(pk=kind["diagnosis_id"], removed_at__isnull=False).exists():
            raise ValidationError(DRAFT_REMOVED)
    value = (
        CodedValue.objects.select_for_update(of=("self",))
        .select_related("part")
        .filter(pk=value_id, case_id=case.pk)
        .first()
    )
    if value.removed_at is not None:
        raise ValidationError(ALREADY_REMOVED, code="removed")
    value.removed_at = max(timezone.now(), value.added_at)
    value.removed_by = current
    value.removal_reason = reason
    value.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    target = f"part {value.part.designator}" if site else f"diagnosis {value.diagnosis_id}"
    record_event(
        actor=current,
        action="codedvalue.removed",
        obj=value,
        before=_audited(value, target),
        after={"removed_at": value.removed_at.isoformat()},
        reason=reason,
    )
    return value
