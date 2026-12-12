"""The order summary shown with the case's material."""

from catalog.models import CaseKind
from histology.status import READY_FOR_REVIEW
from reports.stage import SIGNED_OUT

from . import selectors
from .permissions import responsible
from .status import FURTHER_WORK


def review_history(request, reader, case, assignment):
    if case.case_kind != CaseKind.SURGICAL:
        return {}
    rows = selectors.history(reader, case.pk)
    may_order = case.status in (READY_FOR_REVIEW, FURTHER_WORK, SIGNED_OUT) and responsible(
        reader,
        signed=case.status == SIGNED_OUT,
        assignee=assignment.pathologist_pk if assignment else None,
    )
    if rows or may_order:
        selectors.note(request, reader, case.pk)
    return {
        "may_order_further_work": may_order,
        "further_work_history": tuple(row for row in rows if not row.completion_id),
        "further_work_awaiting": tuple(row for row in rows if row.completion_id),
    }
