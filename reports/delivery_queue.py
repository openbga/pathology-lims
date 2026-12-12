"""Signed report versions with print or fax delivery still to record."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_zone
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lab_profile_views import menu_reading
from core.lists import list_response

from .delivery_selectors import pending_versions

TITLE = "Versions not yet delivered by hand"
PRIORITY = "report__case__priority"


class DeliveryFilter(SearchFilter):
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )


def _ahead(rows, cleaned):
    return rows.filter(ahead_of_default(PRIORITY)) if cleaned.get("ahead") else rows


QUEUE_FILTERS = {"form_class": DeliveryFilter, "search_fields": ("number",), "refine": _ahead}


@transaction.non_atomic_requests
@login_required
@require_GET
def undelivered(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = pending_versions(reader).values(
            "number",
            "signed_at",
            priority_name=F("report__case__priority__name"),
            demonstration=F("report__case__is_demonstration"),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "signed": "signed_at",
                "priority": "report__case__priority__position",
            },
            default_sort="signed",
            template="reports/undelivered.html",
            title=TITLE,
            placeholder="Report version number",
            inline=("ahead",),
            extra=menu_reading(request, reader),
            present=list,
            **QUEUE_FILTERS,
        )
