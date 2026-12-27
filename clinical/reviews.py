"""Reviewing the recorded result of a clinical test.

Who: a staff account holding Can review clinical results (clinical.permissions), checked before
anything is locked and again on the account as the change holds it, and never the person who
recorded the result. Lock order as in clinical.results: the acting account, the case FOR UPDATE,
then the order.

A review is of one result and names the one the person saw, so nobody reviews a correction they
have not seen. The correction of a reviewed result waits for a review of its own; the earlier
review stays with the result it was of. Whatever takes no result takes no review either: a
cancelled order, a closed case and a rejected specimen. An open requisition hold stops it too.

There is no way to refuse a result here: one that is wrong is corrected (clinical.results).

Each review writes its audit event in the same transaction, on the result. The event names the
order, never what the result says.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from cases import stages
from cases.services import lock_case_parts
from core.audit import record_event
from external_systems.services import _held, _id
from requisitions.status import require_material

from .models import ClinicalOrder, ClinicalResultReview
from .permissions import require_reviewer
from .results import on_hold
from .services import ORDER_MISSING, _facts

CANCELLED = "This order was cancelled, so its result takes no review."
NO_RESULT = "This order has no result to review yet."
OWN = "You recorded this result, so someone else reviews it."
REVIEWED = "This result was reviewed already. Nothing was changed."
HELD = "A requisition hold on this specimen or its case stops the review until it is resolved."
CHANGED = (
    "This result was corrected after you opened it, so it was not marked reviewed. Open the order "
    "again to review the latest result."
)


def refusal(user, order, latest):
    """Why this person cannot review the order's latest result now, or None. The case and the
    specimen are the caller's to check."""
    if order.cancelled_at is not None:
        return CANCELLED
    if latest is None:
        return NO_RESULT
    if ClinicalResultReview.objects.filter(result=latest).exists():
        return REVIEWED
    if latest.recorded_by_id == user.pk:
        return OWN
    if on_hold(order.part):
        return HELD
    return None


@transaction.atomic
@stages.follow
def review_result(*, actor, case_id, order_id, result):
    """Record that `actor` reviewed the latest result of an open order. `result` is the sequence of
    the result the person saw. Returns the review."""
    current = _held(actor, require_reviewer)
    order_id = _id(order_id, ORDER_MISSING)
    lock_case_parts(actor=current, case_id=case_id, part_ids=[], clinical=True)
    order = (
        ClinicalOrder.objects.select_for_update(of=("self",))
        .select_related("part", "test_version")
        .filter(pk=order_id, part__case_id=case_id)
        .first()
    )
    if order is None:
        raise ValidationError(ORDER_MISSING)
    if order.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    require_material(case_id, [order.part_id])
    latest = order.results.order_by("-sequence").first()
    if latest is not None and result != latest.sequence:
        raise ValidationError(CHANGED)
    reason = refusal(current, order, latest)
    if reason:
        raise ValidationError(reason)
    review = ClinicalResultReview.objects.create(
        result=latest, reviewed_at=max(timezone.now(), latest.recorded_at), reviewed_by=current
    )
    record_event(
        actor=current,
        action="clinical_result.reviewed",
        obj=latest,
        after={**_facts(order, order.part), "order": order.pk, "result": latest.sequence},
    )
    return review
