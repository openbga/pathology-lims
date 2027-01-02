"""The send-outs of every case a staff member may open, those that wait first."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_zone
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading, send_out_report_limit_text
from core.lists import list_response
from core.models import Lab

from .waiting import report_of, send_out_filters, send_outs, sent_cutoff

TITLE = "Send-outs"


@transaction.non_atomic_requests
@login_required
@require_GET
def send_out_list(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = send_outs(reader).values(
            "number",
            "dispatch_id",
            "report_state",
            "withdrawal_pk",
            "sent_on",
            "test",
            "action",
            "out_count",
            case_id=F("dispatch__case_id"),
            item_count=F("dispatch__item_count"),
            laboratory=F("dispatch__laboratory_revision__name"),
            priority_name=F("dispatch__case__priority__name"),
            demonstration=F("dispatch__case__is_demonstration"),
        )
        lab, now = Lab.objects.filter(pk=1).first(), timezone.now()
        cutoff = sent_cutoff(now, lab)
        # A saved link to the late send-outs must show a filter error if the limit was cleared.
        show_limit = cutoff is not None or request.GET.get("limit")
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "report": ("first", "turn"),
                "sent": "sent_on",
                "destination": ("dispatch__laboratory_revision__name", "number"),
                "priority": "dispatch__case__priority__position",
            },
            default_sort="report",
            template="referrals/send_out_list.html",
            title=TITLE,
            placeholder="Send-out number or test",
            inline=("report", "limit", "out") if show_limit else ("report", "out"),
            more=("destination", "sent_from", "sent_to", "ahead"),
            extra={
                **menu_reading(request, reader),
                "send_out_report_limit": send_out_report_limit_text(lab),
            },
            present=lambda page: [{**row, "report": report_of(row, now, cutoff)} for row in page],
            **send_out_filters(cutoff),
        )
