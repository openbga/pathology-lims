"""The filters of Loans and retrievals, the same for the list and each dashboard figure that opens
it (core.lists.filtered_rows; docs/roadmap.md, Dashboards rule 3)."""

from catalog.selectors import ahead_of_default

from .forms import LoanFilter
from .selectors import loan_status


def loan_filters(today):
    """list_response's (and filtered_rows') filter arguments for the laboratory date `today`, on
    which a loan's status (overdue, say) is worked out."""

    def refine(rows, cleaned):
        if status := cleaned.get("status"):
            rows = rows.filter(loan_status(status, today))
        if cleaned.get("ahead"):
            rows = rows.filter(ahead_of_default("case__priority"))
        return rows

    return {"form_class": LoanFilter, "search_fields": ("case__number",), "refine": refine}
