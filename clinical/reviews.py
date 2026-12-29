"""Reviewing the recorded result of a clinical test, or returning it to be checked again.

Who: a staff account holding Can review clinical results (clinical.permissions), checked before
anything is locked and again on the account as the change holds it, and never the person who
recorded the result or confirmed it. Lock order as in clinical.results: the acting account, the
case FOR UPDATE, then the order.

A review is of one result and names the one the person saw, so nobody reviews a correction they
have not seen. The correction of a reviewed result waits for a review of its own; the earlier
review stays with the result it was of. Whatever takes no result takes no review either: a
cancelled order, a cancelled case and a rejected specimen. An open requisition hold stops it too.
On a signed case the only result to review is a correction.

A return gives a reason in place of the review and names what the person saw in the same way. The
result then takes no review and no other return until it is answered: corrected, or confirmed
unchanged (clinical.results). A requisition hold does not stop a return.

Each review and each return writes its audit event in the same transaction, on the result. The
event names the order, never what the result says; the reason is recorded as written.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from cases import stages
from core.audit import record_event
from external_systems.services import _held, _id, _reason
from requisitions.status import require_material

from .models import ClinicalResultReturn, ClinicalResultReview
from .permissions import require_reviewer
from .results import MOVED, hold_case, on_hold
from .services import ORDER_MISSING, _facts

CANCELLED = "This order was cancelled, so its result takes no review."
NO_RESULT = "This order has no result to review yet."
OWN = "You recorded this result, so someone else reviews it."
CONFIRMED = "You confirmed this result, so someone else reviews it."
RETURNED = "This result was returned and waits to be corrected or confirmed. Nothing was changed."
REVIEWED = "This result was reviewed already. Nothing was changed."
HELD = "A requisition hold on this specimen or its case stops the review until it is resolved."
CHANGED = (
    "This result was corrected after you opened it, so it was not marked reviewed. Open the order "
    "again to review the latest result."
)
CORRECTED = (
    "This result was corrected after you opened it, so it was not returned. Open the order again "
    "to see the latest result."
)


def refusal(user, order, latest, *, returning=False):
    """Why this person cannot review the order's latest result now, or return it, or None. The case
    and the specimen are the caller's to check."""
    if order.cancelled_at is not None:
        return CANCELLED
    if latest is None:
        return NO_RESULT
    if ClinicalResultReview.objects.filter(result=latest).exists():
        return REVIEWED
    if latest.waiting_return:
        return RETURNED
    if latest.recorded_by_id == user.pk:
        return OWN
    if latest.confirmed_by(user):
        return CONFIRMED
    if not returning and on_hold(order.part):
        return HELD
    return None


def _latest(actor, case_id, order_id, result, steps, *, returning=False):
    """The acting account, the order and its latest result, held for this person's review or
    return of the result they saw."""
    current = _held(actor, require_reviewer)
    order_id = _id(order_id, ORDER_MISSING)
    order, latest = hold_case(current, case_id, order_id)
    if order is None:
        raise ValidationError(ORDER_MISSING)
    if order.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    require_material(case_id, [order.part_id])
    if latest is not None and result != latest.sequence:
        raise ValidationError(CORRECTED if returning else CHANGED)
    if latest is not None and steps != latest.steps:
        raise ValidationError(MOVED)
    refused = refusal(current, order, latest, returning=returning)
    if refused:
        raise ValidationError(refused)
    return current, order, latest


@transaction.atomic
@stages.follow
def review_result(*, actor, case_id, order_id, result, steps=0):
    """Record that `actor` reviewed the latest result of an open order. `result` is the sequence of
    the result the person saw and `steps` how often it had been returned or confirmed. Returns the
    review."""
    current, order, latest = _latest(actor, case_id, order_id, result, steps)
    review = ClinicalResultReview.objects.create(
        result=latest, reviewed_at=max(timezone.now(), latest.changed_at), reviewed_by=current
    )
    record_event(
        actor=current,
        action="clinical_result.reviewed",
        obj=latest,
        after={**_facts(order, order.part), "order": order.pk, "result": latest.sequence},
    )
    return review


@transaction.atomic
@stages.follow
def return_result(*, actor, case_id, order_id, result, reason, steps=0):
    """Send the latest result of an open order back to be checked, with a reason. `result` and
    `steps` as in review_result. Returns the ClinicalResultReturn."""
    current, order, latest = _latest(actor, case_id, order_id, result, steps, returning=True)
    reason = _reason(reason)
    returned = ClinicalResultReturn.objects.create(
        result=latest,
        returned_at=max(timezone.now(), latest.changed_at),
        returned_by=current,
        reason=reason,
    )
    record_event(
        actor=current,
        action="clinical_result.returned",
        obj=latest,
        after={**_facts(order, order.part), "order": order.pk, "result": latest.sequence},
        reason=reason,
    )
    return returned
