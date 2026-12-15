"""Staff lists for selected cases and the rescreens that need a decision."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.http import HttpResponseBadRequest
from django.urls import reverse
from django.views.decorators.http import require_safe

from cases.days import laboratory_zone
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response

from .queues import CASE_QUEUE_COLUMNS, SCREENING_FILTERS, queue_location
from .rescreen_queues import QUEUE_ACCESS, RESCREENING, rescreening_cases

QUEUE_LABELS = {"waiting": "Waiting", "changed": "Changed"}
QUEUE_TIMES = {"waiting": "Selected", "changed": "Rescreened"}
EMPTY_MESSAGES = {
    "waiting": (
        "No cases waiting for you to rescreen",
        "Selected cases appear here when they are ready for you to rescreen.",
    ),
    "changed": (
        "No rescreens awaiting a decision",
        "Cases appear here when a changed result still needs a decision.",
    ),
}


def _url(queue):
    return reverse(RESCREENING, query={"queue": queue})


@transaction.non_atomic_requests
@require_safe
@login_required
def rescreening_queue(request):
    queues = request.GET.getlist("queue")
    if len(queues) > 1 or (queues and queues[0] not in QUEUE_ACCESS):
        return HttpResponseBadRequest("Choose a rescreening queue.")
    with one_reading():
        reader = reading_account(request)
        allowed = [name for name, permits in QUEUE_ACCESS.items() if permits(reader)]
        if not allowed:
            raise PermissionDenied
        queue = queues[0] if queues else allowed[0]
        rows = rescreening_cases(reader, queue).values(
            "pk", "number", "is_demonstration", "queued_at", priority_name=F("priority__name")
        )
        empty_title, empty_body = EMPTY_MESSAGES[queue]
        return list_response(
            request,
            queryset=rows,
            columns={**CASE_QUEUE_COLUMNS, "queued": "queued_at"},
            default_sort="queued",
            template="cytology/rescreening.html",
            title="Rescreening",
            placeholder="Case number",
            inline=("priority", "ahead"),
            extra={
                **menu_reading(request, reader),
                "laboratory_zone": laboratory_zone().key,
                "queues": [
                    {"label": QUEUE_LABELS[name], "url": _url(name), "current": name == queue}
                    for name in allowed
                ],
                "grid": f"cytology.rescreening.{queue}",
                "time_label": QUEUE_TIMES[queue],
                "clear_url": _url(queue),
                "hidden": queue_location(request, queue=queue),
                "empty_title": empty_title,
                "empty_body": empty_body,
            },
            **SCREENING_FILTERS,
        )
