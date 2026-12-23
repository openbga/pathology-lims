"""What the outage pages read. A receipt conflicts while another receipt, of any outage, names the
same case, or while its case is cancelled, unless a supervisor confirmed that match. Conflicts are
worked out on each read, so cancelling a case later shows on its receipt at once. Case numbers,
organizations and times only: never the patient."""

import datetime
from dataclasses import dataclass

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from cases.days import laboratory_zone
from core.models import AuditEvent

from .models import ChangeKind, Outage, Outcome, PaperReceipt, PaperReceiptChange
from .permissions import can_resolve, require_reader

SHARED, CANCELLED = "shared", "cancelled"
CONFLICTING = "conflicting"
CONFLICT_LABEL = "Conflicting match"
# On rows of `with_conflicts`.
CONFLICT = Q(shared=True, shared_confirmed=False) | Q(
    case__cancelled_at__isnull=False, cancelled_confirmed=False
)
UNRESOLVED = Q(outcome=Outcome.UNMATCHED) | CONFLICT
ON_LOG = ~Q(outcome=Outcome.NOT_ON_LOG)
STATUSES = (
    ("unresolved", "To resolve"),
    (Outcome.UNMATCHED.value, Outcome.UNMATCHED.label),
    (CONFLICTING, CONFLICT_LABEL),
    (Outcome.MATCHED.value, Outcome.MATCHED.label),
    (Outcome.NO_CASE.value, Outcome.NO_CASE.label),
    (Outcome.NOT_ON_LOG.value, Outcome.NOT_ON_LOG.label),
)


def with_conflicts(receipts):
    others = PaperReceipt.objects.filter(case_id=OuterRef("case_id")).exclude(pk=OuterRef("pk"))
    return receipts.annotate(shared=Exists(others))


def status_filter(status):
    if status == "unresolved":
        return UNRESOLVED
    if status == CONFLICTING:
        return CONFLICT
    if status == Outcome.MATCHED:
        return Q(outcome=Outcome.MATCHED) & ~CONFLICT
    return Q(outcome=status)


def conflicts_of(receipt):
    """What a receipt of `with_conflicts` (its case read) conflicts with and nobody confirmed."""
    found = []
    if receipt.shared and not receipt.shared_confirmed:
        found.append(SHARED)
    if (
        receipt.case is not None
        and receipt.case.cancelled_at is not None
        and not receipt.cancelled_confirmed
    ):
        found.append(CANCELLED)
    return found


def others_of(receipt):
    """The other receipts, of any outage, that name the same case."""
    return PaperReceipt.objects.filter(case_id=receipt.case_id).exclude(pk=receipt.pk)


def evidence_of(conflicts, others):
    """Each conflict as a word a form carries, the other receipts by id. A page passes the ones it
    shows, never a later reading of them."""
    found = [CANCELLED] if CANCELLED in conflicts else []
    if SHARED in conflicts:
        found += [f"{SHARED}-{other.pk}" for other in others]
    return found


def overlapping(outage):
    """Other lists whose paper log covers part of the same time, the newest few."""
    return list(
        Outage.objects.filter(
            started_at__lt=outage.ended_at, ended_at__gt=outage.started_at
        ).exclude(pk=outage.pk)[:5]
    )


def status_of(receipt):
    """(label, tone) of a receipt of `with_conflicts`."""
    if conflicts_of(receipt):
        return CONFLICT_LABEL, "warning"
    tone = {Outcome.UNMATCHED: "warning", Outcome.MATCHED: "success"}.get(
        receipt.outcome, "neutral"
    )
    return Outcome(receipt.outcome).label, tone


def _count(receipts):
    return Coalesce(
        Subquery(
            receipts.filter(outage=OuterRef("pk"))
            .order_by()
            .values("outage")
            .annotate(total=Count("pk"))
            .values("total"),
            output_field=IntegerField(),
        ),
        0,
    )


def outages_of(user):
    """Every outage, with `receipt_count` (those on the paper log) and `unresolved`."""
    require_reader(user)
    receipts = PaperReceipt.objects.all()
    return Outage.objects.annotate(
        receipt_count=_count(receipts.filter(ON_LOG)),
        unresolved=_count(with_conflicts(receipts).filter(UNRESOLVED)),
    )


def receipts_of(user, outage_id):
    require_reader(user)
    return with_conflicts(PaperReceipt.objects.filter(outage_id=outage_id)).select_related(
        "received_by", "entered_by", "case"
    )


OUTAGE_EVENTS = {
    "outage.opened": "List opened",
    "outage.corrected": "Paper log period corrected",
    "outage.closed": "List closed",
    "outage.reopened": "List reopened",
}


def shown_time(moment):
    """A time as the laboratory's clock showed it."""
    return timezone.localtime(moment, laboratory_zone()).strftime("%Y-%m-%d %H:%M")


def _period(facts):
    return tuple(
        shown_time(datetime.datetime.fromisoformat(facts[name]))
        for name in ("started_at", "ended_at")
    )


def outage_history(outage):
    history = []
    events = (
        AuditEvent.objects.filter(object_type=Outage._meta.label_lower, object_id=str(outage.pk))
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    for event in events:
        changes = []
        if event.action == "outage.corrected":
            before, after = _period(event.before), _period(event.after)
            changes = [
                (label, old, new)
                for label, old, new in zip(("Started", "Ended"), before, after, strict=True)
                if old != new
            ]
        total = event.after.get("paper_total")
        history.append(
            {
                "title": OUTAGE_EVENTS.get(event.action, "Changed"),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": "" if total is None else f"Receipts counted on the paper log: {total}",
            }
        )
    return history


@dataclass(frozen=True)
class ReceiptPage:
    receipt: PaperReceipt
    outage: Outage
    status: str
    tone: str
    conflicts: tuple
    others: tuple  # the other receipts that name the case
    differs: bool  # the case records another receiver or time than the paper
    history: tuple
    can_change: bool
    can_resolve: bool


def _receipt_history(receipt):
    history, before = [], None
    changes = PaperReceiptChange.objects.filter(receipt=receipt).select_related(
        "received_by", "recorded_by", "case"
    )
    for change in changes.order_by("sequence"):
        shown = {
            "Temporary number": change.number,
            "Received by": person(change.received_by),
            "Received": shown_time(change.received_at),
            "Case": change.case.number if change.case else "",
        }
        history.append(
            {
                "title": ChangeKind(change.kind).label,
                "at": change.recorded_at,
                "actor": change.recorded_by,
                "reason": change.reason,
                "changes": [
                    (label, before[label], value)
                    for label, value in shown.items()
                    if before is not None and before[label] != value
                ],
            }
        )
        before = shown
    return tuple(history)


def person(user):
    return user.get_full_name() or user.get_username()


def receipt_page(user, pk):
    require_reader(user)
    receipt = (
        with_conflicts(PaperReceipt.objects.filter(pk=pk))
        .select_related("outage", "received_by", "entered_by", "case__client", "case__received_by")
        .get()
    )
    case = receipt.case
    others = ()
    if case is not None:
        others = tuple(others_of(receipt).select_related("outage").order_by("pk"))
    status, tone = status_of(receipt)
    open_list = receipt.outage.closed_at is None
    return ReceiptPage(
        receipt,
        receipt.outage,
        status,
        tone,
        tuple(conflicts_of(receipt)),
        others,
        case is not None
        and (
            case.received_by_id != receipt.received_by_id
            or case.received_at.replace(second=0, microsecond=0) != receipt.received_at
        ),
        _receipt_history(receipt),
        open_list,
        open_list and can_resolve(user),
    )
