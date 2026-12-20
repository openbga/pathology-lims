"""The archive's figures on the Histotechnologist's dashboard (core.dashboards; docs/roadmap.md,
Dashboards): open retrieval requests and overdue loans.

Each counts the rows of Loans and retrievals through that list's own filters (archive.loan_queues)
with the Status of the link it opens, so the figure and the list count the same loans. Counts,
loan numbers and times only: never the requester, the borrower or the purpose.
"""

from django.conf import settings
from django.db.models import DateTimeField, F, Func, Value

from core.dashboards import WORK, Figure, register

from .selectors import OVERDUE, REQUESTED

ROLES = ("histotechnologist",)


class DayStart(Func):
    """The first instant of a date column in the laboratory's time zone, so a return date reads as
    a time on the dashboard: "Oldest due 3 days ago" counts laboratory dates (core.dashboards
    .waited). SQL: (date::timestamp AT TIME ZONE zone)."""

    arg_joiner = "::timestamp AT TIME ZONE "
    template = "(%(expressions)s)"
    output_field = DateTimeField()


def _rows(status):
    def rows(reading):
        from cases.days import laboratory_date
        from core.lists import filtered_rows

        from .loan_queues import loan_filters
        from .selectors import loans_of

        return filtered_rows(
            loans_of(reading.reader),
            {"status": status},
            **loan_filters(laboratory_date(reading.now)),
        )

    return rows


def register_figures():
    register(
        Figure(
            key="retrieval_requests",
            label="Retrieval requests",
            roles=ROLES,
            section=WORK,
            area="archive",
            icon="archive",
            unit="request",
            definition="Requests to retrieve blocks or slides with no loan recorded and not "
            "cancelled. The oldest is by when the request was recorded.",
            rows=_rows(REQUESTED),
            url="archive:loans",
            params={"status": REQUESTED},
            oldest=lambda: F("requested_at"),
            oldest_word="requested",
            ahead="case__priority",
            demonstration="case__is_demonstration",
        )
    )
    register(
        Figure(
            key="overdue_loans",
            label="Overdue loans",
            roles=ROLES,
            section=WORK,
            area="archive",
            icon="clock-history",
            unit="loan",
            definition="Loans with a block or slide still out after their return date, in the "
            "laboratory's dates. The oldest is by the return date.",
            rows=_rows(OVERDUE),
            url="archive:loans",
            params={"status": OVERDUE},
            oldest=lambda: DayStart(F("due_on"), Value(settings.TIME_ZONE)),
            oldest_word="due",
            ahead="case__priority",
            demonstration="case__is_demonstration",
            tone="danger",
        )
    )
