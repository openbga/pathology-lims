"""The order summary shown with the case's material."""

from catalog.models import CaseKind
from histology.status import READY_FOR_REVIEW
from reports.stage import SIGNED_OUT

from . import selectors
from .models import Order
from .status import FURTHER_WORK


def review_history(request, reader, case, *, may_order):
    """Use the caller's scoped case and assignment, from its one reading."""
    rows = ()
    if Order.objects.filter(case_id=case.pk).exists():
        rows = selectors.history(reader, case.pk)
        selectors.note(request, reader, case.pk)
    return {
        "may_order_further_work": may_order
        and case.case_kind == CaseKind.SURGICAL
        and case.status in (READY_FOR_REVIEW, FURTHER_WORK, SIGNED_OUT),
        "further_work_history": tuple(row for row in rows if not row.completion_id),
        "further_work_awaiting": tuple(row for row in rows if row.completion_id),
    }
