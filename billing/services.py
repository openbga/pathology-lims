"""Recording a case's bill-to party and coverage details.

Who: billing staff (billing.permissions), checked again on the account as the change holds it
(accounts.acting.hold_actor). The fields that hold patient information (billing.models.MARKED)
are given, and so changed, only by an account that also holds Can view patient information;
without it the change leaves their stored values as they are. How: the change holds the acting
account, locks the case and then its details, refuses a cancelled case, rechecks the revision the
form was drawn with (0 before anything is recorded), refuses a save that changes nothing, and
records an attributed audit event in the same transaction. Changing recorded details needs a
reason; the first record does not. The audit event withholds the marked values
(core.patient_information) and names the fields that changed, never what a marked one held.
"""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actor
from cases.models import Case
from catalog.services import NO_CHANGE, _optional_reason, _reason, _text, _whole
from core.audit import record_event, snapshot
from core.patient_information import may_view
from patients.permissions import NEEDS_PERMISSION

from .models import DATES, EDITABLE, MARKED, NUMBER_MAX, TEXT_MAX, BillingDetails, BillTo
from .permissions import require_biller

CHANGED = "This case's bill-to and coverage details changed. Review them as they are now."
CASE_MISSING = "Choose a case from the list."
CANCELLED = "This case is cancelled: its bill-to and coverage details no longer change."
EMPTY = "Enter at least one detail before saving."
LIMITS = {
    "bill_to_other": NUMBER_MAX,
    "member_number": NUMBER_MAX,
    "group_number": NUMBER_MAX,
    "subscriber_relationship": NUMBER_MAX,
    "authorization_reference": NUMBER_MAX,
}


def _held_biller(actor):
    """The acting account held until the transaction ends, its role checked again on that
    reading: a role taken away while the change waited refuses the change."""
    require_biller(actor)  # who asks, before anything is locked
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_biller(current)
    return current


def _limit(name):
    base = name.removeprefix("secondary_")
    return LIMITS.get(base, TEXT_MAX)


def _value(name, value):
    """One field as given at the service boundary, cleaned: text stripped and within its length,
    a date as a date or None."""
    if name in DATES:
        if value is None or (
            isinstance(value, datetime.date) and not isinstance(value, datetime.datetime)
        ):
            return value
        raise ValidationError({name: "Give a date."})
    value = _text(name, value).strip()
    if len(value) > _limit(name):
        raise ValidationError({name: f"Keep this to {_limit(name)} characters."})
    return value


def _bill_to(details):
    if details.bill_to and details.bill_to not in BillTo.values:
        raise ValidationError({"bill_to": "Choose a bill-to party from the list."})
    if details.bill_to == BillTo.OTHER and not details.bill_to_other:
        raise ValidationError({"bill_to_other": "Name the other bill-to party."})
    if details.bill_to != BillTo.OTHER:
        details.bill_to_other = ""


def _dates(details):
    for prefix in ("", "secondary_"):
        start = getattr(details, f"{prefix}effective_from")
        end = getattr(details, f"{prefix}effective_to")
        if start and end and end < start:
            raise ValidationError(
                {f"{prefix}effective_to": "The coverage cannot end before it starts."}
            )


def _values(details):
    return {name: getattr(details, name) for name in EDITABLE}


def _locked_case(case_id):
    if not _whole(case_id) or not 0 < case_id < 2**63:
        raise ValidationError(CASE_MISSING)
    case = (
        Case.objects.select_for_update()
        .filter(pk=case_id)
        .only("pk", "cancelled_at", "patient_id")
        .first()
    )
    if case is None:
        raise ValidationError(CASE_MISSING)
    if case.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    return case


@transaction.atomic
def record_details(*, actor, case_id, expected_revision, reason="", **data):
    """Record or change the case's bill-to party and coverage. `data` holds the fields to set
    (billing.models.EDITABLE); a field not given keeps its stored value. `expected_revision` is the
    revision the form showed: 0 when nothing was recorded yet."""
    actor = _held_biller(actor)
    unknown = set(data) - set(EDITABLE)
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    if set(data) & set(MARKED) and not may_view(actor):
        raise PermissionDenied(NEEDS_PERMISSION)
    if not _whole(expected_revision) or expected_revision < 0:
        raise ValidationError(
            "The form's revision is not readable. Reload the case and save again."
        )
    cleaned = {name: _value(name, value) for name, value in data.items()}
    case = _locked_case(case_id)
    details = BillingDetails.objects.select_for_update().filter(case=case).first()
    if (details.revision if details else 0) != expected_revision:
        raise ValidationError(CHANGED)
    first = details is None
    reason = _optional_reason(reason) if first else _reason(reason)
    if first:
        now = timezone.now()
        details = BillingDetails(
            case=case, recorded_by=actor, changed_by=actor, recorded_at=now, changed_at=now
        )
    before = None if first else snapshot(details)
    values = _values(details)
    for name, value in cleaned.items():
        setattr(details, name, value)
    _bill_to(details)
    _dates(details)
    after = _values(details)
    if first and not any(value not in ("", None) for value in after.values()):
        raise ValidationError(EMPTY)
    if not first and after == values:
        raise ValidationError(NO_CHANGE)
    if not first:
        details.revision += 1
        details.changed_by = actor
        details.changed_at = timezone.now()
    details.full_clean(exclude=["case", "recorded_by", "changed_by"])
    details.save()
    audited = snapshot(details)
    # Which fields changed, by name: a marked value is withheld on both sides, so the names are
    # what tells a change of one apart (as patients.services.update_patient records).
    audited["changed"] = sorted(name for name in EDITABLE if values[name] != after[name])
    record_event(
        actor=actor,
        action="billingdetails.recorded" if first else "billingdetails.changed",
        obj=details,
        before=before,
        after=audited,
        reason=reason,
    )
    return details
