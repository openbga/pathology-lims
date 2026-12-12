"""Further-work figures over the same rows and filters as their destination lists."""

from django.db.models import Case, Count, F, Min, Q, Value, When

from catalog.selectors import ahead_of_default
from core.dashboards import GROUPED, WORK, Figure, figure_url, register
from core.lists import filtered_rows
from signout.permissions import can_take

from .queue_forms import GROUPS
from .queues import BENCH_FILTERS, DEMONSTRATION, ORDER_FILTERS, PRIORITY, bench_orders, my_waiting


def _mine(reading):
    return filtered_rows(my_waiting(reading.reader), {}, **ORDER_FILTERS)


def _bench_by_kind(reading):
    group = Case(
        *(When(kind__in=kinds, then=Value(code)) for code, (_, kinds) in GROUPS.items()),
    )
    rows = filtered_rows(bench_orders(reading.reader), {}, **BENCH_FILTERS)
    aggregate = (
        rows.order_by()
        .values(group=group)
        .annotate(
            count=Count("pk"),
            oldest=Min("ordered_at"),
            ahead=Count("pk", filter=ahead_of_default(PRIORITY)),
            demonstration=Count("pk", filter=Q(**{DEMONSTRATION: True})),
        )
    )
    by_group = {row["group"]: row for row in aggregate}
    table = [
        {
            "label": label,
            "count": count.get("count", 0),
            "oldest": count.get("oldest"),
            "ahead": count.get("ahead", 0),
            "demonstration": count.get("demonstration", 0),
            "url": figure_url(BENCH_FIGURE, {"kind": code}),
            "ahead_url": figure_url(BENCH_FIGURE, {"kind": code, "ahead": "yes"}),
        }
        for code, (label, _) in GROUPS.items()
        for count in (by_group.get(code, {}),)
    ]
    return {"count": sum(row["count"] for row in table), "rows": table}


WAITING_FIGURE = Figure(
    key="my_waiting_for_further_work",
    label="My cases waiting for further work",
    roles=("pathologist",),
    section=WORK,
    area="review",
    icon="layers",
    unit="case",
    definition="One case per current assignment with an open order before sign-out, or per case "
    "with an open order you placed after sign-out while you can sign out cases. The wait starts "
    "when your oldest open order was placed.",
    rows=_mine,
    url="further_work:waiting",
    oldest=lambda: F("ordered_at"),
    oldest_word="ordered",
    ahead=PRIORITY,
    demonstration=DEMONSTRATION,
    shown=lambda reading: can_take(reading.reader),
)

BENCH_FIGURE = Figure(
    key="further_work_to_cut_and_stain",
    label="Further work to cut and stain",
    roles=("histotechnologist",),
    section=WORK,
    area="staining",
    icon="layers",
    unit="order",
    definition="Open orders before and after sign-out, one row per order in the linked queue, "
    "grouped by request. Levels and recuts includes deeper sections and unstained slides. The "
    "wait starts when the oldest open order in the group was placed.",
    rows=None,
    url="further_work:queue",
    kind=GROUPED,
    values=_bench_by_kind,
    oldest_word="ordered",
)


def register_figures():
    register(WAITING_FIGURE)
    register(BENCH_FIGURE)
