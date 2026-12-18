"""The open cases on the Rescreening lists and their dashboard figures."""

from django.core.exceptions import PermissionDenied
from django.db.models import DateTimeField, F, Func, Value

from cases.selectors import open_cases

from .permissions import can_rescreen
from .workload_selectors import can_supervise

RESCREENING = "cytology:rescreening"
QUEUE_ACCESS = {"waiting": can_rescreen, "changed": can_supervise}

# Project the timestamp from the same state used by the write services. A NULL timestamp
# leaves a case out of the queue. Only the waiting queue checks the primary authors.
_QUEUE_TIME = {
    "waiting": """
        (SELECT state.selected_at FROM (VALUES (%(expressions)s)) AS candidate(case_id, reader_id)
         CROSS JOIN LATERAL cytology_rescreen_state(candidate.case_id) AS state
         WHERE state.stage = 'waiting'
           AND state.enrolled_by_id IS DISTINCT FROM candidate.reader_id
           AND state.primary_author_id IS DISTINCT FROM candidate.reader_id)
    """,
    "changed": """
        (SELECT state.result_at FROM cytology_rescreen_state(%(expressions)s) AS state
         WHERE state.stage = 'changed')
    """,
}


def rescreening_cases(user, queue):
    """Authorize and scope before querying selection or result times."""
    if not QUEUE_ACCESS[queue](user):
        raise PermissionDenied
    args = (F("pk"), Value(user.pk)) if queue == "waiting" else (F("pk"),)
    queued_at = Func(*args, template=_QUEUE_TIME[queue], output_field=DateTimeField())
    return (
        open_cases(user)
        .filter(gynecology_workflow__isnull=False)
        .annotate(queued_at=queued_at)
        .filter(queued_at__isnull=False)
    )
