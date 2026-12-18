"""Permanent identifiers in part and numeric order, including retired material.

Pass the case read through case_records. A write already holds the case and its parts,
and takes the specific block, then slide, here.
"""

from dataclasses import dataclass

from django.db.models import Exists, OuterRef

from cases.models import Case, Part
from cases.selectors import case_records
from cases.status import with_status
from consultations.return_guards import is_received
from histology.models import Block, Slide
from requisitions.status import rejected_parts
from stations.identifiers import Item, item_for
from stations.models import Kind


def valid_id(value):
    return type(value) is int and 1 <= value < 2**63


def case_key(user, case_id):
    scope = case_records(user)
    if not valid_id(case_id):
        raise Case.DoesNotExist
    return (
        with_status(scope)
        .values_list(
            "pk",
            "number",
            "revision",
            "patient_id",
            "is_demonstration",
            "cancelled_at",
            "status",
            named=True,
        )
        .get(pk=case_id)
    )


@dataclass(frozen=True)
class Material:
    item: Item
    part_id: int
    revisions: tuple
    status: str
    position: tuple
    received: bool


def _material(case, part, block=None, slide=None):
    status = ""
    if block and block.is_withdrawn:
        status = "Withdrawn"
    if slide and slide.is_rejected:
        status = "Rejected"
    if part.part_rejected:
        status = f"{status} · Part rejected" if status else "Part rejected"
    return Material(
        item_for(case, part, block, slide),
        part.pk,
        (case.revision, part.revision, block and block.revision, slide and slide.revision),
        status,
        (part.sequence, block.number if block else 0, slide.number if slide else 0),
        (slide or block or part).outside_receipt,
    )


def items(case, kind=None, item_id=None, *, lock=False):
    # Keep every identifier in history, including direct slides and withdrawn blocks.
    parts = Part.objects.filter(case_id=case.pk).annotate(
        part_rejected=Exists(rejected_parts(case.pk).filter(part_id=OuterRef("pk"))),
        outside_receipt=is_received(Kind.PART),
    )
    blocks = Block.objects.filter(part__case_id=case.pk).annotate(
        outside_receipt=is_received(Kind.BLOCK)
    )
    slides = Slide.objects.filter(part__case_id=case.pk).annotate(
        outside_receipt=is_received(Kind.SLIDE)
    )
    if kind == Kind.PART:
        parts = parts.filter(pk=item_id)
        blocks = blocks.none()
        slides = slides.none()
    elif kind == Kind.BLOCK:
        parts = parts.filter(blocks__pk=item_id)
        blocks = blocks.filter(pk=item_id)
        slides = slides.none()
    elif kind == Kind.SLIDE:
        parts = parts.filter(slides__pk=item_id)
        blocks = blocks.filter(slides__pk=item_id)
        slides = slides.filter(pk=item_id)
    if lock:
        blocks = blocks.select_for_update(of=("self",))
        slides = slides.select_for_update(of=("self",))
    parts = {
        p.pk: p
        for p in parts.select_related("case").only(
            "designator", "sequence", "revision", "containers", "case__number"
        )
    }
    blocks = {
        b.pk: b for b in blocks.only("part_id", "number", "revision", "withdrawn_at").order_by("pk")
    }
    rows = []
    if kind in (None, Kind.PART):
        rows.extend(_material(case, p) for p in parts.values() if p.containers is not None)
    if kind in (None, Kind.BLOCK):
        rows.extend(_material(case, parts[b.part_id], b) for b in blocks.values())
    for s in slides.only("part_id", "block_id", "number", "revision", "rejected_at").order_by("pk"):
        rows.append(_material(case, parts[s.part_id], blocks.get(s.block_id), s))
    return sorted(rows, key=lambda row: row.position)


def one_item(case, kind, item_id, *, lock=False):
    if kind not in (Kind.PART, Kind.BLOCK, Kind.SLIDE) or not valid_id(item_id):
        raise Case.DoesNotExist
    rows = items(case, kind, item_id, lock=lock)
    if not rows:
        raise Case.DoesNotExist
    return rows[0]
