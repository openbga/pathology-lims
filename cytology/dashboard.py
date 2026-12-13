"""Cytology figures counted from the same authorized work as the Screening list."""

from django.db.models import F

from core.dashboards import WORK, Figure, register
from core.lists import filtered_rows

from .permissions import SCREEN_ROLES
from .queues import SCREENING_FILTERS, screening_cases


def _pending_rows(reading):
    return filtered_rows(screening_cases(reading.reader), {}, **SCREENING_FILTERS)


def register_figures():
    register(
        Figure(
            key="nongyn_to_screen",
            label="Non-gynecologic cases to screen",
            roles=SCREEN_ROLES,
            section=WORK,
            area="screening",
            icon="search",
            unit="case",
            definition="Open non-gynecologic cytology cases with at least one active preparation "
            "that needs screening, including preparations whose screening is blocked. Each case "
            "counts once. The oldest is by when the case was received.",
            rows=_pending_rows,
            url="cytology:screening",
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
