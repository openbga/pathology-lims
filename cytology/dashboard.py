"""Cytology figures counted from the same authorized work as the Screening list."""

from django.db.models import F

from core.dashboards import WORK, Figure, register
from core.lists import filtered_rows

from .permissions import SCREEN_ROLES, can_confirm_screening
from .primary import screening_time
from .queues import QUEUE, SCREENING_FILTERS, screening_cases


def _nongyn_rows(reading):
    return filtered_rows(screening_cases(reading.reader), {}, **SCREENING_FILTERS)


def _gynecology_rows(reading):
    return filtered_rows(screening_cases(reading.reader, "gynecology"), {}, **SCREENING_FILTERS)


def _confirmation_rows(reading):
    return filtered_rows(screening_cases(reading.reader, "confirmation"), {}, **SCREENING_FILTERS)


def _confirmation_shown(reading):
    return can_confirm_screening(reading.reader)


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
            rows=_nongyn_rows,
            url=QUEUE,
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="gynecology_to_screen",
            label="Gynecologic cases to screen",
            roles=SCREEN_ROLES,
            section=WORK,
            area="screening",
            icon="search",
            unit="case",
            definition="Open gynecologic cytology cases without a current screening, including "
            "blocked cases. Each case counts once. The oldest is by receipt time.",
            rows=_gynecology_rows,
            url=QUEUE,
            params={"queue": "gynecology"},
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="gynecology_to_confirm",
            label="Gynecologic cases to confirm",
            roles=("pathologist",),
            section=WORK,
            area="cytology_supervision",
            icon="search",
            unit="case",
            definition="Open gynecologic cytology cases with a current screening that awaits "
            "confirmation, including cases that need assignment or reassignment. Each case "
            "counts once. The oldest is by current screening time.",
            rows=_confirmation_rows,
            url=QUEUE,
            params={"queue": "confirmation"},
            shown=_confirmation_shown,
            oldest=screening_time,
            oldest_word="screened",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
