"""The pathologist's waiting and shared addendum lists and the bench's order queue."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_zone
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from reports.amendments import can_amend
from reports.services import can_add_addendum
from signout.permissions import can_take

from .queues import (
    BENCH_FILTERS,
    ORDER_FILTERS,
    awaiting_addendum,
    bench_orders,
    my_waiting,
    present,
    projected,
)

COLUMNS = {
    "case": ("case__case_type__prefix", "case__year", "case__sequence", "sequence"),
    "priority": ("case__priority__position", "ordered_at"),
    "ordered": "ordered_at",
}


def _list(request, *, select, title, empty_title, empty_body, waiting=False, bench=False):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = projected(select(reader))
        return list_response(
            request,
            queryset=rows,
            columns=COLUMNS,
            default_sort="priority",
            template="further_work/queue_list.html",
            title=title,
            placeholder="Case number",
            inline=("kind",) if bench else (),
            more=("priority", "ahead", "ordered_before"),
            extra={
                **menu_reading(request, reader),
                "can_order_further_work": not bench and can_take(reader),
                "can_follow_further_work": not bench and can_add_addendum(reader),
                "can_amend": not bench and can_amend(reader),
                "empty_title": empty_title,
                "empty_body": empty_body,
                "waiting_list": waiting,
                "bench_list": bench,
                "list_noun": "cases" if waiting else "orders",
                "grid_name": request.resolver_match.view_name.replace(":", "."),
            },
            present=present,
            **(BENCH_FILTERS if bench else ORDER_FILTERS),
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def waiting(request):
    return _list(
        request,
        select=my_waiting,
        title="Further work",
        empty_title="No cases waiting for further work",
        empty_body="Cases with an open further-work order appear here.",
        waiting=True,
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def queue(request):
    return _list(
        request,
        select=bench_orders,
        title="Further work to cut and stain",
        empty_title="No further-work orders waiting",
        empty_body="Open orders appear here until completed or cancelled.",
        bench=True,
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def awaiting(request):
    return _list(
        request,
        select=awaiting_addendum,
        title="Awaiting addendum",
        empty_title="No orders awaiting addendum",
        empty_body="Completed orders for signed cases appear here until an addendum is issued.",
    )
