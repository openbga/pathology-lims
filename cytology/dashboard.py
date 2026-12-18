"""Cytology figures counted from the same authorized work as their linked lists."""

from django.db.models import F

from accounts.roles import ROLES
from cases.days import laboratory_date
from core.dashboards import AT_RISK, WORK, Figure, register
from core.demo import is_sealed
from core.lists import filtered_rows

from .correlation_selectors import correlation_rows
from .permissions import (
    SCREEN_ROLES,
    can_confirm_screening,
    can_correlate,
    can_record_workload,
    can_rescreen,
)
from .primary import screening_time
from .queues import QUEUE, SCREENING_FILTERS, screening_cases
from .rescreen_queues import RESCREENING, rescreening_cases
from .workload_selectors import can_supervise, limit_summary, missing_summary, rolling_summary


def _nongyn_rows(reading):
    return filtered_rows(screening_cases(reading.reader), {}, **SCREENING_FILTERS)


def _gynecology_rows(reading):
    return filtered_rows(screening_cases(reading.reader, "gynecology"), {}, **SCREENING_FILTERS)


def _confirmation_rows(reading):
    return filtered_rows(screening_cases(reading.reader, "confirmation"), {}, **SCREENING_FILTERS)


def _confirmation_shown(reading):
    return can_confirm_screening(reading.reader)


def _waiting_rescreen_rows(reading):
    return filtered_rows(rescreening_cases(reading.reader, "waiting"), {}, **SCREENING_FILTERS)


def _changed_rescreen_rows(reading):
    return filtered_rows(rescreening_cases(reading.reader, "changed"), {}, **SCREENING_FILTERS)


def _waiting_rescreen_shown(reading):
    return can_rescreen(reading.reader)


def _changed_rescreen_shown(reading):
    return can_supervise(reading.reader)


def _correlation_rows(reading):
    return correlation_rows(reading.reader, queue="open")


def _correlation_shown(reading):
    return can_correlate(reading.reader)


def _demo(reading):
    if not hasattr(reading, "_cytology_demo"):
        reading._cytology_demo = reading.lab is not None and is_sealed(reading.lab)
    return reading._cytology_demo


def _rolling(reading):
    if not hasattr(reading, "_cytology_rolling"):
        reading._cytology_rolling = rolling_summary(reading.reader, reading.now)
    return reading._cytology_rolling


def _rolling_shown(reading):
    if not _recording_shown(reading):
        return False
    state, _ = _rolling(reading)
    return state.zone_matches and state.allowance is not None


def _recording_shown(reading):
    return can_record_workload(reading.reader)


def _rolling_values(reading):
    state, demonstration = _rolling(reading)
    return {"count": state.slide_count, "demonstration": demonstration}


def _rolling_setting(reading):
    state, _ = _rolling(reading)
    unit = "slide" if state.allowance == 1 else "slides"
    return f"{state.allowance} {unit}" + (" (demonstration)" if _demo(reading) else "")


def _missing_values(reading):
    count, demonstration = missing_summary(reading.reader, reading.now)
    return {"count": count, "demonstration": demonstration}


def _limits(reading):
    if not hasattr(reading, "_cytology_limits"):
        reading._cytology_limits = limit_summary(reading.reader, laboratory_date(reading.now))
    return reading._cytology_limits


def _limits_shown(reading):
    policy, _ = _limits(reading)
    return policy is not None


def _limits_due_values(reading):
    _, counts = _limits(reading)
    count = counts["due"]
    return {"count": count, "demonstration": count if _demo(reading) else 0}


def _limits_setting(reading):
    policy, _ = _limits(reading)
    unit = "month" if policy.review_months == 1 else "months"
    return f"{policy.review_months} calendar {unit}" + (
        " (demonstration)" if _demo(reading) else ""
    )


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

    register(
        Figure(
            key="negative_to_rescreen",
            label="Negative cases to rescreen",
            roles=ROLES,
            section=WORK,
            area="screening",
            icon="search",
            unit="case",
            definition="Open gynecologic cases selected and ready for rescreening. This count "
            "leaves out cases where you recorded the first negative or the current screening. "
            "The oldest is by selection time.",
            rows=_waiting_rescreen_rows,
            url=RESCREENING,
            params={"queue": "waiting"},
            shown=_waiting_rescreen_shown,
            oldest=lambda: F("queued_at"),
            oldest_word="selected",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="rescreens_changed_category",
            label="Rescreens that changed the category",
            roles=ROLES,
            section=WORK,
            area="cytology_supervision",
            icon="search",
            unit="case",
            definition="Open gynecologic cases whose rescreen changed the category and still "
            "needs a decision. An earlier unresolved change can still need a decision after "
            "a new rescreen agrees with the current screening. The oldest is by the current "
            "rescreen time.",
            rows=_changed_rescreen_rows,
            url=RESCREENING,
            params={"queue": "changed"},
            shown=_changed_rescreen_shown,
            oldest=lambda: F("queued_at"),
            oldest_word="rescreened",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )

    register(
        Figure(
            key="correlation_reviews_open",
            label="Correlations and look-back reviews open",
            roles=ROLES,
            section=WORK,
            area="cytology_supervision",
            icon="search",
            unit="review",
            definition="Each open histology correlation or five-year review counts once. "
            "The oldest is by the signing time of the report version that opened the review. "
            "The priority is that of the case that opened the review.",
            rows=_correlation_rows,
            url="cytology:correlation",
            params={"queue": "open"},
            shown=_correlation_shown,
            oldest=lambda: F("signed_at"),
            oldest_word="signed",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )

    register(
        Figure(
            key="my_workload_slides",
            label="My slides in the current 24 hours",
            roles=ROLES,
            section=AT_RISK,
            area="screening",
            icon="clock-history",
            unit="slide",
            definition="Slides from your new screenings and rescreens in the preceding "
            "24 elapsed hours. "
            "The displayed allowance applies today's entered hours to the lower of your "
            "individual limit and the laboratory maximum. Each recorded examination counts.",
            rows=None,
            url="cytology:workload",
            params={"view": "rolling"},
            fragment="rolling",
            values=_rolling_values,
            shown=_rolling_shown,
            setting=_rolling_setting,
        )
    )
    register(
        Figure(
            key="my_workload_missing_days",
            label="My days without hours entered",
            roles=ROLES,
            section=AT_RISK,
            area="screening",
            icon="clock-history",
            unit="day",
            definition="Laboratory dates with your recorded screening or rescreening work "
            "and no hours in "
            "the latest entry. The last 14 laboratory dates include today.",
            rows=None,
            url="cytology:workload",
            params={"view": "missing"},
            fragment="missing-hours",
            values=_missing_values,
            shown=_recording_shown,
            tone="warning",
        )
    )
    register(
        Figure(
            key="workload_limits_due",
            label="Workload limits due for reassessment",
            roles=ROLES,
            section=WORK,
            area="cytology_supervision",
            icon="clock-history",
            unit="screener",
            definition="Active screeners with a reassessment due by 14 laboratory dates "
            "from today, including overdue limits. The laboratory's calendar-month period "
            "starts on the most recent assessment date.",
            rows=None,
            url="cytology:workload-limits",
            params={"due": "yes"},
            values=_limits_due_values,
            shown=_limits_shown,
            setting=_limits_setting,
            tone="warning",
        )
    )
