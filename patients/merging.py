"""Merge two duplicate records, keeping both numbers and their histories.

The comparison and the service use the same read. The page signs what it showed, including
identifier revisions and which cases can still move. The service checks that evidence after
holding the account, the identifier lock, both sex values, both patients and any third-party
holders in id order, their identifiers and the source cases in id order. Each app moves only its
open records. A closed case keeps its original patient and remains reachable through
linked_patient_ids.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Coalesce
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from accounts.roles import has_role, require_staff
from catalog.models import SexValue
from core.audit import record_event
from core.patient_information import may_view
from core.request_logging import current_request_id
from core.signoffs import name_of
from jobs.locks import share_lock

from .models import Patient, PatientIdentifier, PatientMerge
from .selectors import facts_rows
from .services import _flag, _read_committed, _reason, hold_identifiers

MERGE_ROLES = ("supervisor",)
MERGED_INTO = "patient.merged_into"
MERGED_HERE = "patient.merged_here"
IDENTIFIER_MERGED = "patient_identifier.moved_by_merge"
IDENTIFIER_RETIRED = "patient_identifier.retired_by_merge"

NOT_ALLOWED = "Merging needs the Laboratory supervisor role and Can view patient information."
SAME_RECORD = "Choose two different patient records."
CONFIRM_OTHERS = "Confirm that the other patients listed are different people from this patient."
NO_RECORD = "Choose a patient record from the page."
CHANGED = (
    "A patient, case or identifier changed, or the comparison expired. Nothing was merged. "
    "Review both records again before you confirm."
)
ALREADY_MERGED = "Patient {number} was already merged into another record. Nothing was merged."
KEPT_INACTIVE = "Keep an active patient. Reactivate it first, or keep the other record."
KINDS_DIFFER = "A demonstration record can only be merged with another demonstration record."
REASON_LIMIT = 2000
EVIDENCE_SALT = "patients.merge-evidence"
EVIDENCE_MAX_AGE = timedelta(hours=1)


@dataclass(frozen=True)
class Carried:
    """Records an app keeps of a patient. Its callbacks run inside the caller's transaction."""

    label: str
    listed: object
    move: object


CARRIED = []


def when_patients_merged(label, *, listed, move):
    """Register what app `label` moves with a merge (its AppConfig.ready(); once)."""
    if not any(item.label == label for item in CARRIED):
        CARRIED.append(Carried(label, listed, move))


def may_merge(user):
    return has_role(user, *MERGE_ROLES) and may_view(user)


def _pk(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError(NO_RECORD)
    return value


def linked_patient_ids(user, patient_id):
    """The survivor first, then every record merged into it, starting from any of their ids.

    Only staff may resolve a patient. Consumers intersect the result with their own scope and
    continue to attribute a historical read or a signed report to its patient at that time.
    """
    require_staff(user)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH RECURSIVE ancestors AS (
                SELECT id, merged_into_id FROM patients_patient WHERE id = %s
                UNION
                SELECT p.id, p.merged_into_id FROM patients_patient p
                JOIN ancestors a ON p.id = a.merged_into_id
            ), relatives AS (
                SELECT id, true AS survivor FROM ancestors WHERE merged_into_id IS NULL
                UNION
                SELECT p.id, false FROM patients_patient p
                JOIN relatives r ON p.merged_into_id = r.id
            )
            SELECT id FROM relatives ORDER BY survivor DESC, id
            """,
            [_pk(patient_id)],
        )
        return tuple(row[0] for row in cursor)


@dataclass(frozen=True)
class _Comparison:
    kept: object
    merged: object
    carried: dict
    identifiers: tuple
    refusal: str | None
    other_holders: tuple = ()
    other_identifiers: tuple = ()

    @property
    def moved(self):
        return [row.number for row in self.carried.get("cases", ()) if not row.closed]

    @property
    def linked(self):
        return [row.number for row in self.carried.get("cases", ()) if row.closed]

    @property
    def retired(self):
        return sum(row.already_held for row in self.identifiers if row.patient_id == self.merged.pk)

    @property
    def moving(self):
        return sum(row.patient_id == self.merged.pk for row in self.identifiers) - self.retired


@sensitive_variables()
def _comparison(actor, kept_id, merged_id, *, lock=False):
    """Read the identifiers as ids and revision numbers. Compare their keys inside PostgreSQL."""
    if not may_merge(actor):
        raise PermissionDenied(NOT_ALLOWED)
    pair = [_pk(kept_id), _pk(merged_id)]
    if kept_id == merged_id:
        raise ValidationError(SAME_RECORD)
    records = Patient.objects.filter(pk__in=pair).order_by("pk")
    # An identifier that names no external system is the same only as another that names none (0
    # is no system's id), so retiring a copy never loses the system it names.
    same = PatientIdentifier.objects.alias(named_system=Coalesce("system_id", 0)).filter(
        patient_id=kept_id,
        is_active=True,
        named_system=Coalesce(OuterRef("system_id"), 0),
        scheme_id=OuterRef("scheme_id"),
        issuer_key=OuterRef("issuer_key"),
        value_key=OuterRef("value_key"),
    )
    # A redundant copy stays inactive on the source. For each other active identifier
    # being transferred, apply the same cross-patient rule as services._holder_ids.
    # Different issuers or systems still match. No value or matching key leaves the database.
    moving = PatientIdentifier.objects.filter(patient_id=merged_id, is_active=True).exclude(
        Exists(same)
    )
    others = (
        PatientIdentifier.objects.filter(
            Exists(moving.filter(scheme_id=OuterRef("scheme_id"), value_key=OuterRef("value_key"))),
            is_active=True,
            patient__is_active=True,
        )
        .exclude(patient_id__in=pair)
        .order_by("pk")
    )
    if lock:
        # The identifier lock serializes changes of holder and active status. Include third
        # parties in the same lock order as an ordinary move or a competing merge, then read
        # their revisions again. A simultaneous correction can change a holder's details.
        holder_ids = set(others.values_list("patient_id", flat=True))
        sexes = dict(records.values_list("pk", "sex_id"))
        share_lock(SexValue, sexes.values())
        held = dict(
            Patient.objects.filter(pk__in=holder_ids.union(pair))
            .order_by("pk")
            .select_for_update()
            .values_list("pk", "sex_id")
        )
        if {pk: held.get(pk) for pk in pair} != sexes:
            raise ValidationError(CHANGED, code="changed")
        others = others.select_for_update(of=("self",))
    facts = {row.pk: row for row in facts_rows(records)}
    if len(facts) != 2:
        raise ValidationError(NO_RECORD)
    kept, merged = facts[kept_id], facts[merged_id]
    already = records.filter(merged_into__isnull=False).values_list("number", flat=True).first()
    refusal = None
    if already:
        refusal = ALREADY_MERGED.format(number=already)
    elif not kept.is_active:
        refusal = KEPT_INACTIVE
    elif kept.is_demonstration != merged.is_demonstration:
        refusal = KINDS_DIFFER
    if refusal:
        return _Comparison(kept, merged, {}, (), refusal)

    other_identifiers = tuple(others.values_list("pk", "revision", "patient_id", named=True))
    current_ids = {row.patient_id for row in other_identifiers}
    if lock and current_ids != holder_ids:
        raise ValidationError(CHANGED, code="changed")
    other_holders = tuple(
        Patient.objects.filter(pk__in=current_ids)
        .order_by("pk")
        .values_list("pk", "number", "is_demonstration", "revision", named=True)
    )
    identifiers = PatientIdentifier.objects.filter(patient_id__in=pair).order_by("pk")
    if lock:
        identifiers = identifiers.select_for_update(of=("self",))
    rows = tuple(
        identifiers.annotate(
            already_held=Exists(same.filter(is_active=OuterRef("is_active")))
        ).values_list("pk", "patient_id", "revision", "is_active", "already_held", named=True)
    )
    carried = {item.label: item.listed(actor, merged_id, lock=lock) for item in CARRIED}
    return _Comparison(kept, merged, carried, rows, None, other_holders, other_identifiers)


def _claim(actor, comparison):
    # Never send names, keys or a digest someone can compare against guessed identifying data.
    kept, merged = comparison.kept, comparison.merged
    state = (
        (kept.revision, kept.sex, kept.age, kept.is_active),
        (merged.revision, merged.sex, merged.age, merged.is_active),
        comparison.identifiers,
        comparison.other_holders,
        comparison.other_identifiers,
        comparison.carried,
    )
    return {
        "actor": actor.pk,
        "kept": kept.pk,
        "merged": merged.pk,
        "shown": salted_hmac(EVIDENCE_SALT, repr(state), algorithm="sha256").hexdigest(),
    }


def _issue(actor, comparison):
    return signing.dumps(_claim(actor, comparison), salt=EVIDENCE_SALT)


def merge_evidence(actor, kept_id, merged_id):
    """Issue the signed comparison for a supervisor, valid for one hour."""
    return _issue(actor, _comparison(actor, kept_id, merged_id))


def _issued(evidence, *, actor_id, kept_id, merged_id):
    if not isinstance(evidence, str) or not evidence:
        raise ValidationError(CHANGED, code="changed")
    try:
        claim = signing.loads(evidence, salt=EVIDENCE_SALT, max_age=EVIDENCE_MAX_AGE)
    except signing.BadSignature:
        raise ValidationError(CHANGED, code="changed") from None
    if (
        not isinstance(claim, dict)
        or claim.get("actor") != actor_id
        or claim.get("kept") != kept_id
        or claim.get("merged") != merged_id
    ):
        raise ValidationError(CHANGED, code="changed")
    return claim


@dataclass(frozen=True)
class MergeResult:
    """A receipt without live relations to a patient or an account."""

    pk: int
    kept_id: int
    merged_id: int
    kept_number: str
    merged_number: str
    case_numbers: tuple
    linked_case_numbers: tuple
    identifiers_moved: int
    identifiers_left: int


@sensitive_variables()
@transaction.atomic
@sensitive_variables()
def merge_patients(*, actor, kept_id, merged_id, reason, evidence, confirm_others=False):
    """A reasoned, signed comparison is required even when the records have no cases."""
    if not may_merge(actor):
        raise PermissionDenied(NOT_ALLOWED)
    _read_committed()
    kept_id, merged_id = _pk(kept_id), _pk(merged_id)
    if kept_id == merged_id:
        raise ValidationError(SAME_RECORD)
    reason = _reason(reason)
    confirm_others = _flag("confirm_others", confirm_others)
    if len(reason) > REASON_LIMIT:
        raise ValidationError({"reason": f"Keep the reason to {REASON_LIMIT} characters or fewer."})
    with holding(actor) as current:
        if current is None or not may_merge(current):
            raise PermissionDenied(NOT_ALLOWED)
        binding = {"actor_id": current.pk, "kept_id": kept_id, "merged_id": merged_id}
        _issued(evidence, **binding)  # Refuse invalid evidence before taking any record locks.
        hold_identifiers()
        comparison = _comparison(current, kept_id, merged_id, lock=True)
        if comparison.refusal:
            raise ValidationError(comparison.refusal)
        # The locks above can outlast a comparison that was valid when the request began.
        if _issued(evidence, **binding) != _claim(current, comparison):
            raise ValidationError(CHANGED, code="changed")
        if comparison.other_holders and not confirm_others:
            raise ValidationError({"confirm_others": CONFIRM_OTHERS})
        return _apply(current, comparison, reason)


@sensitive_variables()
def _apply(current, comparison, reason):
    kept, merged = comparison.kept, comparison.merged
    merge = PatientMerge.objects.create(
        kept_id=kept.pk,
        merged_id=merged.pk,
        kept_number=kept.number,
        merged_number=merged.number,
        case_numbers=comparison.moved,
        linked_case_numbers=comparison.linked,
        identifiers_moved=comparison.moving,
        identifiers_left=comparison.retired,
        reason=reason,
        merged_by=current,
        merged_by_name=name_of(current),
        request_ref=current_request_id(),
        is_demonstration=kept.is_demonstration,
    )
    for item in CARRIED:
        item.move(actor=current, merge=merge, listed=comparison.carried[item.label])

    for row in comparison.identifiers:
        if row.patient_id != merged.pk:
            continue
        # Keep a redundant copy inactive on its source. A search finds one current holder.
        change = {"is_active": False} if row.already_held else {"patient_id": kept.pk}
        PatientIdentifier.objects.filter(pk=row.pk).update(revision=row.revision + 1, **change)
        record_event(
            actor=current,
            action=IDENTIFIER_RETIRED if row.already_held else IDENTIFIER_MERGED,
            obj=PatientIdentifier(pk=row.pk),
            after={
                "from_patient": merged.number,
                "to_patient": kept.number,
                "merge": merge.pk,
                "demonstration": kept.is_demonstration,
            },
            reason=reason,
        )
    Patient.objects.filter(pk=merged.pk).update(
        merged_into_id=kept.pk, is_active=False, revision=merged.revision + 1
    )
    Patient.objects.filter(pk=kept.pk).update(revision=kept.revision + 1)
    summary = {
        "kept": kept.number,
        "merged": merged.number,
        "cases": merge.case_numbers,
        "linked_cases": merge.linked_case_numbers,
        "demonstration": kept.is_demonstration,
        "demonstration_cases": [
            row.number for row in comparison.carried.get("cases", ()) if row.is_demonstration
        ],
        "identifiers_moved": merge.identifiers_moved,
        "identifiers_left": merge.identifiers_left,
        "merge": merge.pk,
    }
    if comparison.other_holders:
        summary["confirmed_different_numbers"] = [row.number for row in comparison.other_holders]
    for action, patient in ((MERGED_INTO, merged), (MERGED_HERE, kept)):
        record_event(
            actor=current,
            action=action,
            obj=Patient(pk=patient.pk),
            before={"revision": patient.revision, "is_active": patient.is_active},
            after={**summary, "revision": patient.revision + 1, "is_active": patient == kept},
            reason=reason,
        )
    return MergeResult(
        merge.pk,
        kept.pk,
        merged.pk,
        kept.number,
        merged.number,
        tuple(merge.case_numbers),
        tuple(merge.linked_case_numbers),
        merge.identifiers_moved,
        merge.identifiers_left,
    )
