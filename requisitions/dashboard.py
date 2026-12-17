"""Staff requisition figures count issues, held cases and overdue oral requests."""

from django.db.models import Count, F, Min, Q

from catalog.selectors import ahead_of_default
from core.dashboards import AT_RISK, WORK, Figure, register
from core.lab_profile_views import oral_limit_text
from core.lists import filtered_rows

from . import selectors
from .queues import DEFICIENCY_FILTERS, HOLD_FILTERS, PAST_LIMIT, oral_filters, receipt_cutoff


def _open(reading):
    rows = filtered_rows(selectors.open_deficiencies(reading.reader), {}, **DEFICIENCY_FILTERS)
    return rows.aggregate(
        count=Count("pk"),
        holding=Count("pk", filter=Q(holding=True)),
        ahead=Count("pk", filter=ahead_of_default("case__priority")),
        oldest=Min("raised_at"),
        demonstration=Count("pk", filter=Q(case__is_demonstration=True)),
    )


def _held(reading):
    return filtered_rows(selectors.held_cases(reading.reader), {}, **HOLD_FILTERS)


def _late(reading):
    cutoff = receipt_cutoff(reading.now, reading.lab)
    return filtered_rows(
        selectors.oral_requests(reading.reader), PAST_LIMIT, **oral_filters(cutoff)
    )


def register_figures():
    register(
        Figure(
            key="open_deficiencies",
            label="Open deficiencies",
            roles=("client_services",),
            section=WORK,
            area="cases",
            icon="file-earmark-text",
            unit="issue",
            definition="Each unresolved issue counts once, including administrative follow-up "
            "after sign-out. The holding count includes only issues that hold a case or part. "
            "The oldest is the first issue raised that remains open.",
            rows=None,
            values=_open,
            url="requisitions:deficiencies",
            oldest_word="raised",
            ahead="case__priority",
        )
    )
    register(
        Figure(
            key="requisition_holds",
            label="Requisition holds",
            roles=("supervisor",),
            section=AT_RISK,
            area="cases",
            icon="pause-circle-fill",
            unit="case",
            definition="Each case with one or more open holds on the case or a part counts once. "
            "The oldest is the earliest hold still open.",
            rows=_held,
            url="requisitions:holds",
            oldest=lambda: F("oldest_hold"),
            oldest_word="raised",
            ahead="priority",
            demonstration="is_demonstration",
            tone="warning",
        )
    )
    register(
        Figure(
            key="oral_requests_past_limit",
            label="Oral requests past the laboratory's limit",
            roles=("client_services",),
            section=AT_RISK,
            area="cases",
            icon="telephone",
            unit="case",
            definition="Cases still awaiting written authorization more than the laboratory's "
            "limit in calendar days after receipt, including signed cases. The oldest is by "
            "receipt. Open Oral requests under Deficiencies for all pending requests.",
            rows=_late,
            url="requisitions:oral-requests",
            params=PAST_LIMIT,
            oldest=lambda: F("case__received_at"),
            oldest_word="received",
            ahead="case__priority",
            demonstration="case__is_demonstration",
            shown=lambda reading: receipt_cutoff(reading.now, reading.lab) is not None,
            absent="An administrator can set the oral authorization limit on Laboratory profile. "
            "Open Oral requests under Deficiencies for all pending requests.",
            setting=lambda reading: oral_limit_text(reading.lab),
            tone="danger",
        )
    )
