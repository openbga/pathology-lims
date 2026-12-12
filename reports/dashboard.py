"""Manual report delivery on the Accessioning and client services dashboard."""

from django.db.models import F

from core.dashboards import WORK, Figure, register
from core.lists import filtered_rows

from .delivery_queue import PRIORITY, QUEUE_FILTERS
from .delivery_selectors import pending_versions


def _waiting(reading):
    return filtered_rows(pending_versions(reading.reader), {}, **QUEUE_FILTERS)


UNDELIVERED = Figure(
    key="report_versions_not_delivered",
    label="Report versions not delivered",
    roles=("client_services",),
    section=WORK,
    area="cases",
    icon="envelope",
    unit="version",
    definition="Each signed version with print or fax delivery still to record counts once. "
    "A voided delivery waits again. The oldest is by when the version was signed.",
    rows=_waiting,
    url="reports:undelivered",
    oldest=lambda: F("signed_at"),
    oldest_word="signed",
    ahead=PRIORITY,
    demonstration="report__case__is_demonstration",
)


def register_figures():
    register(UNDELIVERED)
