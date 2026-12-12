"""Staff follow-up lists. Only the case page reads notes, people and files."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, F, OuterRef, Subquery
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_date, laboratory_zone
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading, oral_limit_text
from core.lists import list_response
from core.models import Lab

from . import selectors
from .queues import DEFICIENCY_FILTERS, HOLD_FILTERS, oral_filters, receipt_cutoff
from .status import holds

CASE_COLUMNS = {
    "case_pk": F("case_id"),
    "case_number": F("case__number"),
    "demonstration": F("case__is_demonstration"),
    "priority_name": F("case__priority__name"),
}


@transaction.non_atomic_requests
@login_required
@require_GET
def deficiencies(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = selectors.open_deficiencies(reader).values(
            "holding", "reason_name", "raised_at", designator=F("part__designator"), **CASE_COLUMNS
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "case__number",
                "status": "holding",
                "part": "part__sequence",
                "reason": "reason_name",
                "raised": "raised_at",
                "priority": "case__priority__position",
            },
            default_sort="raised",
            template="requisitions/deficiencies.html",
            title="Deficiencies",
            placeholder="Case number",
            inline=("holding", "ahead"),
            extra=menu_reading(request, reader),
            present=list,
            **DEFICIENCY_FILTERS,
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def held_cases(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        grouped = holds(OuterRef("pk")).order_by().values("case_id").annotate(total=Count("pk"))
        rows = selectors.held_cases(reader).values(
            "oldest_hold",
            case_pk=F("pk"),
            case_number=F("number"),
            demonstration=F("is_demonstration"),
            priority_name=F("priority__name"),
            hold_count=Subquery(grouped.values("total")),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "holds": "hold_count",
                "raised": "oldest_hold",
                "priority": "priority__position",
            },
            default_sort="raised",
            template="requisitions/holds.html",
            title="Requisition holds",
            placeholder="Case number",
            inline=("ahead",),
            extra=menu_reading(request, reader),
            present=list,
            **HOLD_FILTERS,
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def oral_requests(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = selectors.oral_requests(reader).values(
            "requested_at", received_at=F("case__received_at"), **CASE_COLUMNS
        )
        lab = Lab.objects.filter(pk=1).first()
        now = timezone.now()
        today = laboratory_date(now)
        cutoff = receipt_cutoff(now, lab)

        def present(page):
            result = []
            for row in page:
                received = laboratory_date(row["received_at"])
                row["age"] = (today - received).days
                row["late"] = cutoff is not None and received < cutoff
                result.append(row)
            return result

        # A saved link to the late list must show a filter error if the limit was cleared.
        show_limit = cutoff is not None or request.GET.get("limit")
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "case__number",
                "received": "case__received_at",
                "requested": "requested_at",
                "priority": "case__priority__position",
            },
            default_sort="received",
            template="requisitions/oral_requests.html",
            title="Oral requests",
            placeholder="Case number",
            inline=("ahead", "limit") if show_limit else ("ahead",),
            extra={**menu_reading(request, reader), "oral_limit": oral_limit_text(lab)},
            present=present,
            **oral_filters(cutoff),
        )
