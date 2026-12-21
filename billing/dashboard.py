"""Billing's charge figures on the dashboards (core.dashboards; docs/roadmap.md, "Charge lines and
their export"): Charge lines to review and Ready lines not exported under Work, each the Charge
lines list with its State filter, and Signed-out cases without a charge line under At risk, the
Cases list with Status Signed out and Charge line None a laboratory day after sign-out.

Each counts the rows of the list it opens with that list's own filters (core.lists.filtered_rows),
so a figure and its list agree. The oldest line is by its service date, the oldest case by when
its original report was signed. Nothing here reads patient information."""

from django.db.models import Count, Min, Q

from core.dashboards import AT_RISK, WORK, Figure, register
from core.lists import filtered_rows

TO_REVIEW = {"state": "to_review"}
READY = {"state": "ready"}
LATE = {"status": "signed_out", "charge_line": "late"}


def _line_values(params):
    def values(reading):
        from cases.days import day_start

        from .charge_views import LINE_FILTERS
        from .selectors import charge_lines

        rows = filtered_rows(charge_lines(reading.reader), params, **LINE_FILTERS)
        totals = rows.aggregate(
            count=Count("pk"),
            oldest=Min("service_date"),
            demonstration=Count("pk", filter=Q(case__is_demonstration=True)),
        )
        oldest = totals["oldest"]
        totals["oldest"] = day_start(oldest) if oldest else None
        return totals

    return values


def _late(reading):
    from cases.models import Case
    from cases.selectors import case_records
    from cases.views import LIST_FILTERS

    from .selectors import first_signed

    cases = Case.objects.filter(pk__in=case_records(reading.reader))
    return (
        filtered_rows(cases, LATE, **LIST_FILTERS)
        .annotate(signed=first_signed())
        .aggregate(
            count=Count("pk"),
            oldest=Min("signed"),
            demonstration=Count("pk", filter=Q(is_demonstration=True)),
        )
    )


def register_figures():
    register(
        Figure(
            key="charge_lines_to_review",
            label="Charge lines to review",
            roles=("billing",),
            section=WORK,
            area="charges",
            icon="list-check",
            unit="line",
            definition="Charge lines that are neither reviewed nor voided. The oldest is by "
            "service date.",
            rows=None,
            values=_line_values(TO_REVIEW),
            url="billing:lines",
            params=TO_REVIEW,
            oldest_word="service date",
        )
    )
    register(
        Figure(
            key="ready_lines_not_exported",
            label="Ready lines not exported",
            roles=("billing",),
            section=WORK,
            area="charges",
            icon="download",
            unit="line",
            definition="Reviewed charge lines that are not voided and that no export has taken. "
            "The oldest is by service date.",
            rows=None,
            values=_line_values(READY),
            url="billing:lines",
            params=READY,
            oldest_word="service date",
        )
    )
    register(
        Figure(
            key="signed_cases_without_charge",
            label="Signed-out cases without a charge line",
            roles=("billing",),
            section=AT_RISK,
            area="cases",
            icon="exclamation-triangle",
            unit="case",
            definition="Cases signed out before the laboratory's working day before today "
            "(yesterday while the working week is not set) with no charge line that is not "
            "voided. The "
            "oldest is by when the case was signed out.",
            rows=None,
            values=_late,
            url="cases:list",
            params=LATE,
            oldest_word="signed out",
            tone="warning",
        )
    )
