"""The station's authorized expectation, read for display and again under the case lock.

Pages use one_reading and reading_account. In a write, lock_case_parts precedes the ordered
block and slide locks here. The same material must back a source check and its child checks.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from cases.models import Case, Part
from cases.selectors import open_cases
from catalog.models import CaseKind
from consultations.return_guards import is_returned
from core.signoffs import name_of
from custody import evidence as custody_evidence
from custody.models import Location
from cytology import gynecology
from histology.models import Block, Slide, SlideKind
from histology.status import blocks_without_slides, waiting_to_be_cut_again
from referrals.guards import is_out

from . import submissions
from .identifiers import Item, case_keys, item_for
from .models import Inventory, Kind, Outcome, Scan, Station
from .permissions import require_scanner

PAIRED = (Station.GROSSING, Station.MICROTOMY)


def lookup_token(user):
    require_scanner(user, Station.LOOKUP)
    return submissions.issue(user, submissions.LOOKUP)


@dataclass(frozen=True)
class SlideRow:
    item: Item
    scanned_at: datetime | None
    scanned_by: str


@dataclass(frozen=True)
class Assembly:
    inventory_id: int | None
    started_at: datetime | None
    started_by: str
    changed: bool
    rows: tuple[SlideRow, ...]
    scanned: int
    missing: int
    uncut: int
    recuts: int
    start_token: str


@dataclass(frozen=True)
class Workspace:
    case_id: int
    number: str
    is_demonstration: bool
    patient_id: int
    station: Station
    source: Item
    origin: Item | None
    confirmed: int | None
    expected: tuple[Item, ...]
    token: str
    assembly: Assembly | None
    material: str
    locations: tuple[Location, ...]
    out: tuple[Item, ...] = ()


@dataclass(frozen=True)
class Expectation:
    number: str
    source: Item
    origin: Item | None
    material: str
    expected: tuple[Item, ...]
    confirmed: int | None = None
    inventory: Inventory | None = None
    out: tuple[Item, ...] = ()

    @property
    def inventory_id(self):
        return self.inventory.pk if self.inventory else None

    @property
    def changed(self):
        return self.inventory is not None and (
            bool(self.out)
            or self.inventory.material != self.material
            or self.inventory.slide_ids != [item.pk for item in self.expected]
        )


def _eligible_parts(case_id, station):
    """All active sources of a scoped open case, before choosing a part or a descendant."""
    # A requisition hold allows identity checks. Rejection ends them for the entire part.
    return Part.objects.filter(case_id=case_id, rejection__isnull=True)


def _parts(target):
    parts = _eligible_parts(target.case_id, target.station)
    if target.kind == Kind.PART:
        parts = parts.filter(~is_returned(Kind.PART), pk=target.item_id, containers__isnull=False)
    elif target.kind == Kind.BLOCK:
        parts = parts.filter(blocks__pk=target.item_id)
    elif target.kind == Kind.SLIDE:
        parts = parts.filter(slides__pk=target.item_id)
    return {
        part.pk: part
        for part in parts.select_related("case")
        .only("designator", "revision", "containers", "case__number")
        .order_by("sequence")
    }


def _material(target, parts, *, lock):
    """Restrict both levels to the selected source. Direct slides have no block."""
    blocks = Block.objects.filter(part_id__in=parts).annotate(out=is_out(Kind.BLOCK))
    slides = Slide.objects.filter(part_id__in=parts).annotate(
        out=is_out(Kind.SLIDE), returned=is_returned(Kind.SLIDE)
    )
    if target.kind == Kind.BLOCK:
        blocks = blocks.filter(~is_returned(Kind.BLOCK), pk=target.item_id)
        slides = slides.filter(block_id=target.item_id)
    elif target.kind == Kind.SLIDE:
        blocks = blocks.filter(slides__pk=target.item_id)
        slides = slides.filter(pk=target.item_id)
    elif target.station == Station.MICROTOMY:
        blocks = blocks.none()
        slides = slides.filter(block=None)
    if target.station in (Station.GROSSING, Station.EMBEDDING, Station.PROCESSING):
        blocks = blocks.filter(received=False)
        slides = slides.none()
    elif target.station == Station.MICROTOMY:
        slides = slides.exclude(kind=SlideKind.RECEIVED)
    elif target.station == Station.STAINING:
        slides = slides.filter(stain_revision__isnull=False)
    if lock:
        blocks = blocks.select_for_update(of=("self",))
        slides = slides.select_for_update(of=("self",))
    blocks = {
        b.pk: b
        for b in blocks.only("part_id", "number", "received", "withdrawn_at", "revision").order_by(
            "pk"
        )
    }
    slides = list(
        slides.only("part_id", "block_id", "number", "kind", "rejected_at", "revision").order_by(
            "pk"
        )
    )
    return blocks, slides


def _fingerprint(case, target, parts, blocks, slides):
    # Count even a slide added and later rejected. Staining or checking a slide cannot change
    # which physical slides belong to an assembly count.
    assembly = target.station == Station.ASSEMBLY
    facts = [
        case.pk,
        case.revision,
        [(p.pk, p.revision) for p in parts.values()],
        [(b.pk, b.revision) for b in blocks.values()],
        [(s.pk, s.is_rejected if assembly else s.revision) for s in slides],
    ]
    return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


def _confirmed(user, target, material, confirmed):
    if target.station not in PAIRED or type(confirmed) is not int or not 1 <= confirmed < 2**63:
        return None
    if Scan.objects.filter(
        pk=confirmed,
        actor=user,
        case_id=target.case_id,
        station=target.station,
        source_kind=target.kind,
        source_id=target.item_id,
        confirmed=None,
        outcome=Outcome.MATCHED,
        material=material,
    ).exists():
        return confirmed
    return None


def _review_slides(case, parts, blocks, slides):
    order = {pk: index for index, pk in enumerate(parts)}

    def position(slide):
        block = blocks.get(slide.block_id)
        return order[slide.part_id], block.number if block else 0, slide.number

    return tuple(
        item_for(case, parts[s.part_id], blocks.get(s.block_id), s)
        for s in sorted(slides, key=position)
        if s.kind != SlideKind.UNSTAINED
    )


def _latest(case_id):
    return (
        Inventory.objects.filter(case_id=case_id)
        .select_related("actor")
        .only(
            "started_at",
            "material",
            "slide_ids",
            "actor__username",
            "actor__first_name",
            "actor__last_name",
        )
        .order_by("-pk")
        .first()
    )


def expectation(user, target, confirmed=None, *, lock=False):
    """Resolve an authorized selection. Only an open case can have a new expectation."""
    require_scanner(user, target.station)
    # Every station is about tissue: a clinical case has no work at any of them.
    cases = open_cases(user).exclude(case_type__kind=CaseKind.CLINICAL)
    if target.station in PAIRED:
        cases = cases.exclude(gynecology.workflow())
    case = case_keys(cases).get(pk=target.case_id)
    parts = _parts(target)
    blocks, slides = _material(target, parts, lock=lock)
    material = _fingerprint(case, target, parts, blocks, slides)
    blocks = {pk: b for pk, b in blocks.items() if not b.is_withdrawn}
    slides = [
        s
        for s in slides
        if not s.is_rejected and not s.returned and (s.block_id is None or s.block_id in blocks)
    ]
    out = {(Kind.BLOCK, b.pk) for b in blocks.values() if b.out}
    out.update((Kind.SLIDE, s.pk) for s in slides if s.out)
    if target.station == Station.ASSEMBLY:
        expected = _review_slides(case, parts, blocks, slides)
        return Expectation(
            case.number,
            item_for(case),
            None,
            material,
            expected,
            inventory=_latest(case.pk),
            out=tuple(item for item in expected if (item.kind, item.pk) in out),
        )
    if not parts:
        raise Case.DoesNotExist
    part = next(iter(parts.values()))
    source = item_for(case, part) if part.containers is not None else None
    origin = None
    if target.kind == Kind.BLOCK:
        if target.item_id not in blocks:
            raise Case.DoesNotExist
        block = blocks[target.item_id]
        origin = None if block.received else source
        source = item_for(case, part, block)
    elif target.kind == Kind.SLIDE:
        if not slides or slides[0].kind == SlideKind.UNSTAINED:
            raise Case.DoesNotExist
        slide = slides[0]
        block = blocks.get(slide.block_id)
        if block:
            origin = item_for(case, part, block)
        elif slide.kind != SlideKind.RECEIVED:
            origin = source
        source = item_for(case, part, block, slide)
    if (source.kind, source.pk) in out:
        return Expectation(case.number, source, origin, material, (source,), out=(source,))
    confirmed = _confirmed(user, target, material, confirmed)
    if confirmed is None:
        expected = (source,)
    elif target.station == Station.GROSSING:
        expected = tuple(item_for(case, part, block) for block in blocks.values())
    else:
        expected = tuple(item_for(case, part, blocks.get(s.block_id), s) for s in slides)
    return Expectation(
        case.number,
        source,
        origin,
        material,
        expected,
        confirmed,
        out=tuple(item for item in expected if (item.kind, item.pk) in out),
    )


def inventory_matches(work):
    """Only accepted matches on the current material contribute to a count."""
    if not work.inventory or work.changed:
        return Scan.objects.none()
    return Scan.objects.filter(inventory=work.inventory, outcome=Outcome.MATCHED)


def _assembly(user, target, work):
    inventory = work.inventory
    scans = {
        scan.scanned_id: scan
        for scan in inventory_matches(work)
        .select_related("actor")
        .only(
            "scanned_id",
            "scanned_at",
            "actor__username",
            "actor__first_name",
            "actor__last_name",
        )
    }
    rows = tuple(
        SlideRow(item, scan.scanned_at, name_of(scan.actor))
        if (scan := scans.get(item.pk))
        else SlideRow(item, None, "")
        for item in work.expected
    )
    parts = _eligible_parts(target.case_id, target.station)
    uncut = blocks_without_slides(target.case_id).filter(part__in=parts).count()
    recuts = Slide.objects.filter(waiting_to_be_cut_again(), part__in=parts).count()
    start_token = (
        submissions.issue(
            user, target, work.material, inventory=work.inventory_id, scanned=len(scans)
        )
        if rows and not work.out
        else ""
    )
    return Assembly(
        work.inventory_id,
        inventory.started_at if inventory else None,
        name_of(inventory.actor) if inventory else "",
        work.changed,
        rows,
        len(scans),
        len(rows) - len(scans),
        uncut,
        recuts,
        start_token,
    )


def workspace(user, *, case_id, station, kind, item_id, confirmed=None):
    target = submissions.selection(user, station, case_id, kind, item_id)
    work = expectation(user, target, confirmed)
    assembly = _assembly(user, target, work) if station == Station.ASSEMBLY else None
    token = ""
    locations = ()
    if len(work.expected) > len(work.out) and (
        assembly is None or (work.inventory and not work.changed)
    ):
        locations = custody_evidence.offered(internal=True)
        token = submissions.issue(
            user,
            target,
            work.material,
            work.confirmed,
            work.inventory_id,
            locations=custody_evidence.options(locations),
            heads=custody_evidence.station_heads(work.expected) if locations else "",
        )
    return Workspace(
        case_id,
        work.number,
        work.source.is_demonstration,
        work.source.patient_id,
        target.station,
        work.source,
        work.origin,
        work.confirmed,
        work.expected,
        token,
        assembly,
        work.material,
        locations,
        work.out,
    )
