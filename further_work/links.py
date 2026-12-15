"""Bridges to histology and reporting. Histology hooks run under its service locks."""

from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied
from django.db.models import F

from cases.selectors import case_records, readable_cases
from consultations.return_guards import is_returned, require_available
from custody.material import valid_id
from histology.permissions import can_check
from referrals.guards import require_internal
from reports.models import ReportVersion
from requisitions.status import require_material

from . import history
from .models import EventKind, Order, order_number
from .status import awaiting


def source_returned():
    """A slide order needs its actual parent block as well as the slide."""
    return (
        is_returned("block", "block_id")
        | is_returned("slide", "slide_id")
        | is_returned("block", "slide__block_id")
    )


def _linked(slide_ids):
    """The caller has already scoped the slides. Only the fresh output link counts."""
    return Order.objects.filter(
        events__kind=EventKind.OUTPUT, events__slide_id__in=slide_ids
    ).exclude(events__kind=EventKind.CANCELLED)


def pinned_revision(slide_id):
    order = _linked([slide_id]).select_related("stain_revision").first()
    return (True, order.stain_revision) if order else (False, None)


def _orders(actor, slides):
    if not can_check(actor):
        raise PermissionDenied
    return (
        _linked(slides)
        .filter(case_id__in=readable_cases(actor))
        .annotate(
            patient_now=F("case__patient_id"),
            source_rejected=F("slide__rejected_at"),
            source_parent=F("slide__block_id"),
            output_id=F("events__slide_id"),
        )
        .order_by("pk")
        .select_for_update(of=("self",))
    )


def checked_locked(*, actor, slides):
    """The check service has already enforced staining, custody and control evidence."""
    checked = {slide.pk: slide for slide in slides}
    for order in _orders(actor, checked):
        require_material(order.case_id, [order.part_id])
        if order.source_rejected is None:
            history.append(
                actor,
                order,
                EventKind.COMPLETED,
                patient_id=order.patient_now,
                slide=checked[order.output_id],
            )


def rejected_locked(*, actor, slide):
    # Rejection can reopen completed work on a different item.
    orders = list(_orders(actor, [slide.pk]))
    blocks = [o.block_id for o in orders if o.block_id]
    slides = [o.slide_id for o in orders if o.slide_id]
    require_internal(blocks=blocks, slides=slides)
    require_available(
        blocks=blocks + [o.source_parent for o in orders if o.source_parent], slides=slides
    )
    for order in orders:
        require_material(order.case_id, [order.part_id])
        history.append(
            actor,
            order,
            EventKind.REJECTED,
            patient_id=order.patient_now,
            slide=slide,
            reason=slide.rejected_reason,
        )


def replaced_locked(*, actor, original, replacement):
    for order in _orders(actor, [original.pk]):
        require_material(order.case_id, [order.part_id])
        if order.source_rejected is None:
            history.output(actor, order, patient_id=order.patient_now, slide=replacement)


@dataclass(frozen=True)
class Completion:
    pk: int
    order_id: int
    number: str
    output: str
    recorded_at: datetime
    target_id: int
    target_number: str
    current_target_id: int
    current_target_number: str

    @property
    def prefix(self):
        return f"Further work {self.number}, output {self.output}\n"


def for_addendum(user, case_id, completion_id, *, lock=False):
    """Only the latest unreported completion. For issuance the caller holds the case."""
    from reports.services import can_add_addendum

    if not can_add_addendum(user):
        raise PermissionDenied
    if not valid_id(case_id) or not valid_id(completion_id):
        return None
    requests = awaiting().filter(
        case_id=case_id, case_id__in=readable_cases(user), completion_id=completion_id
    )
    if lock:
        requests = requests.select_for_update(of=("self",))
    row = requests.values(
        "pk",
        "case__number",
        "sequence",
        "target_id",
        "events__output_number",
        "events__recorded_at",
    ).first()
    if not row:
        return None
    versions = list(
        ReportVersion.objects.filter(report__case_id=case_id)
        .order_by("sequence")
        .values_list("pk", "number", "replaces_id")
    )
    numbers = {pk: number for pk, number, _ in versions}
    target = current = row["target_id"]
    for pk, _, previous in versions:
        if previous == current:
            current = pk
    number = order_number(row["case__number"], row["sequence"])
    return Completion(
        completion_id,
        row["pk"],
        number,
        f"{number}-{row['events__output_number']}",
        row["events__recorded_at"],
        target,
        numbers[target],
        current,
        numbers[current],
    )


def issued_orders(user, case_id):
    return dict(
        ReportVersion.objects.filter(
            report__case_id=case_id,
            report__case_id__in=case_records(user),
            further_completion__isnull=False,
        ).values_list("pk", "further_completion__order_id")
    )
