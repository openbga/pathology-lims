"""What the archive pages show: boxes, what each holds, where a block or slide is filed.

Every staff role reads them, as it reads the cases (cases.selectors.case_records). Identifiers are
worked out from the material, never stored with a filing: a block's or slide's identifier never
changes (histology.models.block_label, slide_label).
"""

from dataclasses import dataclass

from django.db.models import Count, Q
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_staff
from cases.models import Case
from cases.selectors import case_records
from core.models import AuditEvent
from core.signoffs import name_of
from custody import material
from histology.models import Block, Slide, block_label, slide_label
from reports.stage import signed_out
from stations.identifiers import resolve
from stations.models import Kind

from .models import Box, Filing
from .permissions import can_file

KIND_LABELS = {Kind.BLOCK: "Block", Kind.SLIDE: "Slide"}
BOX_TYPE = Box._meta.label_lower


@dataclass(frozen=True)
class Item:
    identifier: str
    kind: str
    case_id: int
    patient_id: int
    is_demonstration: bool

    @property
    def label(self):
        return KIND_LABELS[self.kind]


@dataclass(frozen=True)
class Row:
    """One block or slide and where it is filed: `filing` (with its box) or None."""

    item: Item
    filing: Filing | None
    status: str = ""

    @property
    def filed_by(self):
        return name_of(self.filing.filed_by) if self.filing else ""


@dataclass(frozen=True)
class Left:
    """A filing of this box that has ended: removed with `reason`, or filed in box `moved_to`."""

    item: Item
    filing: Filing
    ended_by: str
    moved_to: Box | None


OUT = "Out on a send-out"
RETURNED = "Returned to the referring laboratory"


def away(blocks, slides):
    """{(kind, pk): why it is not on the shelf} for these block and slide ids: out on a send-out
    or returned to the referring laboratory. Either can happen after an item is filed (a send-out
    of a signed-out case); the filing stays, and the pages say where the item is."""
    from consultations.return_guards import effective
    from referrals.guards import outstanding

    if not blocks and not slides:
        return {}
    found = {}
    for kind, pk in (
        outstanding()
        .filter(Q(kind=Kind.BLOCK, item_id__in=blocks) | Q(kind=Kind.SLIDE, item_id__in=slides))
        .values_list("kind", "item_id")
    ):
        found[(kind, pk)] = OUT
    for block, slide in (
        effective()
        .filter(Q(receipt__block_id__in=blocks) | Q(receipt__slide_id__in=slides))
        .values_list("receipt__block_id", "receipt__slide_id")
    ):
        found[(Kind.BLOCK, block) if block else (Kind.SLIDE, slide)] = RETURNED
    return found


def _joined(*parts):
    return " · ".join(part for part in parts if part)


def boxes(user):
    require_staff(user)
    return Box.objects.annotate(items=Count("filings", filter=Q(filings__ended_at__isnull=True)))


def items_of(filings):
    """{filing pk: Item} for these filings, in two queries whatever their number."""
    block_ids = [filing.block_id for filing in filings if filing.block_id]
    slide_ids = [filing.slide_id for filing in filings if filing.slide_id]
    fields = ("part__designator", "part__case__number", "part__case__patient_id")
    blocks = {
        block.pk: block
        for block in Block.objects.filter(pk__in=block_ids)
        .select_related("part__case")
        .only("number", *fields, "part__case__is_demonstration")
    }
    slides = {
        slide.pk: slide
        for slide in Slide.objects.filter(pk__in=slide_ids)
        .select_related("part__case", "block")
        .only("number", "block__number", *fields, "part__case__is_demonstration")
    }
    found = {}
    for filing in filings:
        if filing.block_id:
            block = blocks[filing.block_id]
            part, kind = block.part, Kind.BLOCK
            identifier = block_label(part.case.number, part.designator, block.number)
        else:
            slide = slides[filing.slide_id]
            part, kind = slide.part, Kind.SLIDE
            identifier = slide_label(
                part.case.number,
                part.designator,
                slide.block.number if slide.block_id else None,
                slide.number,
            )
        found[filing.pk] = Item(
            identifier, kind, part.case_id, part.case.patient_id, part.case.is_demonstration
        )
    return found


@dataclass(frozen=True)
class BoxPage:
    box: Box
    contents: tuple
    left: tuple
    history: tuple
    created_by: str
    can_file: bool

    @property
    def items(self):
        """Every item shown, for the page's access records."""
        return [row.item for row in self.contents] + [row.item for row in self.left]


def _history(box):
    entries = []
    events = (
        AuditEvent.objects.filter(object_type=BOX_TYPE, object_id=str(box.pk))
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    labels = {"room": "Room", "cabinet": "Cabinet", "drawer": "Drawer"}
    for event in events:
        before, after = event.before or {}, event.after or {}
        created = event.action.endswith("created")
        changes = [
            (label, before.get(name), after.get(name))
            for name, label in labels.items()
            if not created and before.get(name) != after.get(name)
        ]
        entries.append(
            {
                "title": "Box added" if created else "Box moved",
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": f"At {Box(**{n: after.get(n, '') for n in labels}).position}"
                if created
                else "",
            }
        )
    return tuple(entries)


def box_page(user, pk):
    require_staff(user)
    box = Box.objects.select_related("created_by").get(pk=pk)
    open_filings = list(
        Filing.objects.filter(box=box, ended_at__isnull=True)
        .select_related("filed_by")
        .order_by("-filed_at", "-pk")
    )
    ended = list(
        Filing.objects.filter(box=box, ended_at__isnull=False)
        .select_related("ended_by", "successor__box")
        .order_by("-ended_at", "-pk")
    )
    items = items_of(open_filings + ended)
    left = []
    for filing in ended:
        successor = getattr(filing, "successor", None)
        left.append(
            Left(
                items[filing.pk],
                filing,
                name_of(filing.ended_by),
                successor.box if successor is not None else None,
            )
        )
    gone = away(
        [filing.block_id for filing in open_filings if filing.block_id],
        [filing.slide_id for filing in open_filings if filing.slide_id],
    )
    return BoxPage(
        box,
        tuple(
            Row(
                items[filing.pk],
                filing,
                gone.get(
                    (Kind.BLOCK, filing.block_id)
                    if filing.block_id
                    else (Kind.SLIDE, filing.slide_id),
                    "",
                ),
            )
            for filing in open_filings
        ),
        tuple(left),
        _history(box),
        name_of(box.created_by),
        can_file(user),
    )


def _open_filings(rows):
    """{(kind, pk): open Filing with its box} for these material rows."""
    blocks = [row.item.pk for row in rows if row.item.kind == Kind.BLOCK]
    slides = [row.item.pk for row in rows if row.item.kind == Kind.SLIDE]
    if not blocks and not slides:
        return {}
    filings = Filing.objects.filter(
        Q(block_id__in=blocks) | Q(slide_id__in=slides), ended_at__isnull=True
    ).select_related("box", "filed_by")
    return {
        (Kind.BLOCK, f.block_id) if f.block_id else (Kind.SLIDE, f.slide_id): f for f in filings
    }


def _rows(case, records):
    records = [record for record in records if record.item.kind in KIND_LABELS]
    filings = _open_filings(records)
    gone = away(
        [record.item.pk for record in records if record.item.kind == Kind.BLOCK],
        [record.item.pk for record in records if record.item.kind == Kind.SLIDE],
    )
    return tuple(
        Row(
            Item(
                record.item.identifier,
                record.item.kind,
                case.pk,
                case.patient_id,
                case.is_demonstration,
            ),
            filings.get((record.item.kind, record.item.pk)),
            _joined(
                record.status,
                gone.get((record.item.kind, record.item.pk))
                if (record.item.kind, record.item.pk) in filings
                else "",
            ),
        )
        for record in records
    )


@dataclass(frozen=True)
class Found:
    """What a find shows: the case's number and the rows of its blocks and slides."""

    case_id: int
    patient_id: int
    number: str
    rows: tuple
    signed_out: bool


@sensitive_variables("identifier")
def find(user, identifier):
    """The block or slide scanned, or every block and slide of the part or case scanned, with
    where each is filed; None when the identifier names nothing this reader may open."""
    item = resolve(user, identifier) if isinstance(identifier, str) else None
    if item is None:
        return None
    case = material.case_key(user, item.case_id)
    records = material.items(case)
    if item.kind == Kind.PART:
        records = [record for record in records if record.part_id == item.pk]
    elif item.kind in KIND_LABELS:
        records = [
            record
            for record in records
            if (record.item.kind, record.item.pk) == (item.kind, item.pk)
        ]
    return Found(
        case.pk,
        case.patient_id,
        case.number,
        _rows(case, records),
        Case.objects.filter(signed_out(), pk=case.pk).exists(),
    )


@dataclass(frozen=True)
class Panel:
    rows: tuple
    signed_out: bool
    can_file: bool


def case_panel(user, facts):
    """The Archive panel of a case's page: each block and slide and its box, once the case is
    signed out or anything of it is filed. Drawn in the page's one reading."""
    case = material.case_key(user, facts.pk)
    is_signed = case_records(user).filter(signed_out(), pk=case.pk).exists()
    if (
        not is_signed
        and not Filing.objects.filter(
            Q(block__part__case_id=case.pk) | Q(slide__part__case_id=case.pk), ended_at__isnull=True
        ).exists()
    ):
        return None
    rows = _rows(case, material.items(case))
    if not rows:
        return None
    return Panel(rows, is_signed, can_file(user))
