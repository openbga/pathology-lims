"""Conditions on previously scoped cases. Lists also restrict orders to their reader."""

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce

from histology.models import Slide
from stations.models import Kind

from .models import Event, EventKind, Order, order_number

FURTHER_WORK = "further_work"
FURTHER_WORK_LABEL = "Further work"


def _active():
    return Order.objects.filter(case__cancelled_at=None, part__rejection=None)


def _latest():
    return Event.objects.filter(order_id=OuterRef("pk")).order_by("-sequence")


def outstanding():
    """A request remains open until its last event is completion or cancellation.

    Rejection invalidates an earlier completion. So does withdrawal of a result
    before an addendum is issued. A case cancellation or part rejection stops
    the affected work permanently through its own attributed history.
    """
    latest = Coalesce(Subquery(_latest().values("kind")[:1]), Value(""))
    return (
        _active()
        .alias(last_event=latest)
        .exclude(last_event__in=(EventKind.CANCELLED, EventKind.COMPLETED))
    )


def awaiting():
    return (
        _active()
        .filter(target__isnull=False)
        .annotate(completion_id=Subquery(_latest().values("pk")[:1]))
        .filter(
            events__pk=F("completion_id"),
            events__kind=EventKind.COMPLETED,
            events__issued_version=None,
        )
    )


def needed(orders, blocks, slides):
    """{(kind, pk): order number} for those of these block and slide ids that one of `orders`
    (outstanding or awaiting) needs: the block or slide it names, and the block its named slide was
    cut from, because the new output is cut from that block. The earliest order is named."""
    if not blocks and not slides:
        return {}
    # The slides are read first: one condition on a slide's block and an order's own columns would
    # read every order the laboratory has placed.
    slides = {*slides, *Slide.objects.filter(block_id__in=blocks).values_list("pk", flat=True)}
    found = {}
    for block, slide, parent, number, sequence in (
        orders.filter(Q(block_id__in=blocks) | Q(slide_id__in=slides))
        .order_by("case_id", "sequence")
        .values_list("block_id", "slide_id", "slide__block_id", "case__number", "sequence")
    ):
        for key in ((Kind.BLOCK, block or parent), (Kind.SLIDE, slide)):
            found.setdefault(key, order_number(number, sequence))
    return found


def register():
    from cases.status import register_stage

    reached = Exists(outstanding().filter(case_id=OuterRef("pk"), target=None))
    register_stage(FURTHER_WORK, FURTHER_WORK_LABEL, Q(reached))


def work_count(case_id):
    """Every order and event advances the history, even a request immediately cancelled."""
    counts = Order.objects.filter(case_id=case_id).aggregate(
        orders=Count("pk", distinct=True), events=Count("events")
    )
    return counts["orders"] + counts["events"]
