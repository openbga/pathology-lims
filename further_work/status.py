"""Conditions on previously scoped cases. Lists also restrict orders to their reader."""

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce

from .models import Event, EventKind, Order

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
