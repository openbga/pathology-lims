"""The Screening worklist and the filter contract for its dashboard figure."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.views.decorators.http import require_safe

from cases.days import laboratory_zone
from cases.selectors import open_cases
from catalog.models import Priority
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lab_profile_views import menu_reading
from core.lists import list_response
from histology.forms import AHEAD, priority_order_field

from .coverage import pending_screening
from .permissions import require_screener


def screening_cases(user):
    """Open cases the screener can work, once per case with any pending preparation."""
    require_screener(user)
    return open_cases(user).filter(pending_screening())


class ScreeningFilter(SearchFilter):
    # Open cases can still name priorities that are no longer offered for new cases.
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.order_by("-is_active", "position", "name", "pk"),
        required=False,
        empty_label="Any priority",
    )
    ahead = priority_order_field()


def _priority_order(queryset, cleaned):
    if cleaned.get("ahead") == AHEAD:
        return queryset.filter(ahead_of_default())
    return queryset


SCREENING_FILTERS = {
    "form_class": ScreeningFilter,
    "search_fields": ("number",),
    "filter_fields": {"priority": "priority"},
    "refine": _priority_order,
}

SCREENING_COLUMNS = {
    "number": ("case_type__prefix", "year", "sequence"),
    "priority": ("priority__position", "received_at"),
    "received": "received_at",
}


@transaction.non_atomic_requests  # one_reading opens its own transaction
@require_safe
@login_required
def screening_queue(request):
    with one_reading():
        reader = reading_account(request)
        rows = screening_cases(reader).values(
            "pk", "number", "received_at", "is_demonstration", priority_name=F("priority__name")
        )
        return list_response(
            request,
            queryset=rows,
            columns=SCREENING_COLUMNS,
            default_sort="priority",
            template="cytology/screening.html",
            title="Screening",
            placeholder="Case number",
            inline=("priority", "ahead"),
            extra={**menu_reading(request, reader), "laboratory_zone": laboratory_zone().key},
            **SCREENING_FILTERS,
        )
