"""The same filters for each dashboard count and the list it opens."""

from datetime import timedelta
from functools import partial

from django import forms
from django.db.models.functions import TruncDate

from cases.days import laboratory_date, laboratory_zone
from catalog.selectors import ahead_of_default
from core.forms import SearchFilter


class QueueFilter(SearchFilter):
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )


class DeficiencyFilter(QueueFilter):
    holding = forms.ChoiceField(
        label="Status",
        required=False,
        choices=(("", "All open deficiencies"), ("yes", "On hold"), ("no", "Administrative")),
    )


class OralFilter(QueueFilter):
    limit = forms.ChoiceField(
        label="Time since receipt",
        required=False,
        choices=(("", "All pending requests"), ("over", "Past the limit")),
    )

    def __init__(self, *args, cutoff, **kwargs):
        super().__init__(*args, **kwargs)
        self.cutoff = cutoff

    def clean_limit(self):
        value = self.cleaned_data["limit"]
        if value and self.cutoff is None:
            raise forms.ValidationError("The laboratory has not set an oral authorization limit.")
        return value


def _priority(rows, cleaned, path):
    return rows.filter(ahead_of_default(path)) if cleaned.get("ahead") else rows


def _issues(rows, cleaned):
    if holding := cleaned.get("holding"):
        rows = rows.filter(holding=holding == "yes")
    return _priority(rows, cleaned, "case__priority")


DEFICIENCY_FILTERS = {
    "form_class": DeficiencyFilter,
    "search_fields": ("case__number",),
    "refine": _issues,
}
HOLD_FILTERS = {
    "form_class": QueueFilter,
    "search_fields": ("number",),
    "refine": partial(_priority, path="priority"),
}
PAST_LIMIT = {"limit": "over"}


def receipt_cutoff(now, lab):
    """Only receipts on a laboratory date *before* this date are past the target."""
    days = getattr(lab, "oral_authorization_limit_days", None)
    return laboratory_date(now) - timedelta(days=days) if days is not None else None


def oral_filters(cutoff):
    def refine(rows, cleaned):
        rows = _priority(rows, cleaned, "case__priority")
        if cleaned.get("limit"):
            # Compare calendar dates in the laboratory zone, even over a clock change.
            rows = rows.alias(
                receipt_date=TruncDate("case__received_at", tzinfo=laboratory_zone())
            ).filter(receipt_date__lt=cutoff)
        return rows

    return {
        "form_class": partial(OralFilter, cutoff=cutoff),
        "search_fields": ("case__number",),
        "refine": refine,
    }
