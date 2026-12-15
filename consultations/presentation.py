"""Safe projections of the outside inventory for staff case and receipt pages."""

from dataclasses import dataclass

from django.urls import reverse

from cases.status import is_closed
from histology.models import block_label
from labels.models import LabelKind
from labels.permissions import can_print

from . import selectors
from .models import ReceiptKind

PRINT_KINDS = {
    ReceiptKind.TISSUE: (LabelKind.CONTAINER, "Print container labels"),
    ReceiptKind.BLOCK: (LabelKind.CASSETTE, "Print cassette labels"),
    ReceiptKind.SLIDE: (LabelKind.SLIDE, "Print slide labels"),
}


@dataclass(frozen=True)
class ReceivedItem:
    pk: int
    label: str
    kind: str
    group: str
    parent: str
    unmarked: bool
    status: str


def item_row(line, *, group_rejected=False):
    parent = ""
    if line.slide_id and line.slide.block_id:
        parent = block_label(line.part.case.number, line.part.designator, line.slide.block.number)
    status = ""
    if group_rejected or (line.slide_id and line.slide.rejected_at):
        status = "Rejected"
    elif (line.block_id and line.block.withdrawn_at) or (
        line.slide_id and line.slide.block_id and line.slide.block.withdrawn_at
    ):
        status = "Withdrawn"
    return ReceivedItem(
        pk=line.pk,
        label=line.label,
        kind=line.get_kind_display(),
        group=line.part.designator,
        parent=parent,
        unmarked=line.unmarked,
        status=status,
    )


def case_panel(user, facts, requisition_parts):
    if not facts.consultation_workflow:
        return None
    lines = list(selectors.receipt_lines(user, facts.pk))
    items = [
        item_row(
            line,
            group_rejected=bool(
                (status := requisition_parts.get(line.part_id)) and status.rejected
            ),
        )
        for line in lines
    ]
    label_links = []
    if not is_closed(facts.status) and can_print(user):
        present = {line.kind for line in lines}
        label_links = [
            (label, reverse("labels:print", args=[facts.pk, kind]))
            for received_kind, (kind, label) in PRINT_KINDS.items()
            if received_kind in present
        ]
    return {"items": items, "label_links": label_links}
