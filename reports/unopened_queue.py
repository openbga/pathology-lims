"""Signed report versions the ordering practice has not opened in the portal (reports.opening)."""

from functools import partial

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_date, laboratory_zone
from catalog.selectors import ahead_of_default
from clients.models import Client
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading, unopened_report_limit_text
from core.lists import list_response
from core.lookups import RemoteSelect
from core.models import Lab

from .delivery_queue import PRIORITY, DeliveryFilter
from .opening import unopened_versions, waiting_cutoff, with_access

TITLE = "Reports not opened"
PAST_LIMIT = {"limit": "over"}


class UnopenedFilter(DeliveryFilter):
    client = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=RemoteSelect("clients"),
        required=False,
        empty_label="Any organization",
        label="Ordering organization",
    )
    limit = forms.ChoiceField(
        label="Time waited",
        required=False,
        choices=(("", "Any"), ("over", "Past the limit")),
    )

    def __init__(self, *args, cutoff, **kwargs):
        super().__init__(*args, **kwargs)
        self.cutoff = cutoff

    def clean_limit(self):
        value = self.cleaned_data["limit"]
        if value and self.cutoff is None:
            raise forms.ValidationError("The laboratory has not set a limit for unopened reports.")
        return value


def unopened_filters(cutoff):
    """The filters of the list, which the dashboard figure applies too."""

    def refine(rows, cleaned):
        if cleaned.get("ahead"):
            rows = rows.filter(ahead_of_default(PRIORITY))
        if cleaned.get("limit"):
            rows = rows.filter(follow_up__waits_from__lt=cutoff)
        return rows

    return {
        "form_class": partial(UnopenedFilter, cutoff=cutoff),
        "search_fields": ("number",),
        "filter_fields": {"client": "report__case__client"},
        "refine": refine,
    }


@transaction.non_atomic_requests
@login_required
@require_GET
def unopened(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = with_access(unopened_versions(reader)).values(
            "number",
            "signed_at",
            "can_open",
            waits_from=F("follow_up__waits_from"),
            client_name=F("report__case__client__name"),
            site_name=F("report__case__site__name"),
            priority_name=F("report__case__priority__name"),
            demonstration=F("report__case__is_demonstration"),
        )
        lab, now = Lab.objects.filter(pk=1).first(), timezone.now()
        today, cutoff = laboratory_date(now), waiting_cutoff(now, lab)

        def present(page):
            return [
                {
                    **row,
                    "days": (today - laboratory_date(row["waits_from"])).days,
                    "late": cutoff is not None and row["waits_from"] < cutoff,
                }
                for row in page
            ]

        # A saved link to the late versions must show a filter error if the limit was cleared.
        show_limit = cutoff is not None or request.GET.get("limit")
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "client": ("report__case__client__name", "report__case__site__name"),
                "waiting": ("follow_up__waits_from", "pk"),
                "signed": "signed_at",
                "priority": "report__case__priority__position",
            },
            default_sort="waiting",
            template="reports/unopened.html",
            title=TITLE,
            placeholder="Report version number",
            inline=("client", "ahead", "limit") if show_limit else ("client", "ahead"),
            extra={
                **menu_reading(request, reader),
                "unopened_report_limit": unopened_report_limit_text(lab),
            },
            present=present,
            **unopened_filters(cutoff),
        )
