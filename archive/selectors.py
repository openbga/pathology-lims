"""What the archive pages show: boxes, what each holds, where a block or slide is filed, the
loans and retrieval requests of blocks and slides with their status, and their disposals.

Every staff role reads them, as it reads the cases (cases.selectors.case_records). Identifiers are
worked out from the material, never stored with a filing: a block's or slide's identifier never
changes (histology.models.block_label, slide_label).
"""

from dataclasses import dataclass

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_staff
from cases.days import laboratory_date
from cases.models import Case
from cases.selectors import case_records
from core.models import AuditEvent
from core.signoffs import name_of
from custody import material
from histology.models import Block, Slide, block_label, slide_label
from reports.stage import signed_out
from stations.identifiers import resolve
from stations.models import Kind

from .models import Box, Disposal, DisposalItem, Filing, Loan, LoanItem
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
    """{(kind, pk): why it is not on the shelf} for these block and slide ids: out on a send-out,
    returned to the referring laboratory or out on a loan. Each can happen after an item is filed
    (a send-out of a signed-out case); the filing stays, and the pages say where the item is."""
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
    for key in on_loan(blocks, slides):
        found[key] = ON_LOAN_LABEL
    return found


def _joined(*parts):
    return " · ".join(part for part in parts if part)


def boxes(user):
    require_staff(user)
    return Box.objects.annotate(items=Count("filings", filter=Q(filings__ended_at__isnull=True)))


def items_of(filings):
    """{pk: Item} for these filings (or loan items: anything with a block_id or a slide_id), in two
    queries whatever their number."""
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
    blocks = [filing.block_id for filing in open_filings if filing.block_id]
    slides = [filing.slide_id for filing in open_filings if filing.slide_id]
    gone = away(blocks, slides)
    disposed = disposal_states(blocks, slides)

    def status(filing):
        key = (Kind.BLOCK, filing.block_id) if filing.block_id else (Kind.SLIDE, filing.slide_id)
        return _joined(disposed.get(key, ""), gone.get(key, ""))

    return BoxPage(
        box,
        tuple(Row(items[filing.pk], filing, status(filing)) for filing in open_filings),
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


def _away(gone, filings, key):
    """Where an item is instead of its shelf: out on a loan whether filed or not; out on a
    send-out or returned only for a filed item, whose page would otherwise send staff to its box."""
    reason = gone.get(key, "")
    return reason if key in filings or reason == ON_LOAN_LABEL else ""


def _rows(case, records):
    records = [record for record in records if record.item.kind in KIND_LABELS]
    filings = _open_filings(records)
    blocks = [record.item.pk for record in records if record.item.kind == Kind.BLOCK]
    slides = [record.item.pk for record in records if record.item.kind == Kind.SLIDE]
    gone = away(blocks, slides)
    disposed = disposal_states(blocks, slides)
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
                disposed.get((record.item.kind, record.item.pk), ""),
                _away(gone, filings, (record.item.kind, record.item.pk)),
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
    loans: tuple = ()  # (loan, status label), newest first


def case_panel(user, facts):
    """The Archive panel of a case's page: each block and slide and its box, once the case is
    signed out, anything of it is filed or in a disposal not cancelled (a cancelled case's material
    can be disposed of), and the case's loans and retrieval requests. Drawn in the page's one
    reading."""
    case = material.case_key(user, facts.pk)
    is_signed = case_records(user).filter(signed_out(), pk=case.pk).exists()
    today = laboratory_date(timezone.now())
    loans = tuple(
        (loan, STATUS_LABELS[status_of(loan, today)])
        for loan in loans_of(user).filter(case_id=case.pk).order_by("-requested_at", "-pk")
    )
    shelved = (
        is_signed
        or Filing.objects.filter(
            Q(block__part__case_id=case.pk) | Q(slide__part__case_id=case.pk), ended_at__isnull=True
        ).exists()
        or DisposalItem.objects.filter(
            Q(block__part__case_id=case.pk) | Q(slide__part__case_id=case.pk), released=False
        ).exists()
    )
    rows = _rows(case, material.items(case)) if shelved else ()
    if not rows and not loans:
        return None
    return Panel(rows, is_signed, can_file(user), loans)


# --- Loans and retrievals -----------------------------------------------------------------------

# Status keys, in a loan's order, with their labels: the Status filter of Loans and retrievals,
# the loan's page and the dashboard figures use the same conditions (loan_status).
REQUESTED, AUTHORIZED, ON_LOAN, OVERDUE, RETURNED_ALL, CANCELLED = (
    "requested",
    "authorized",
    "on_loan",
    "overdue",
    "returned",
    "cancelled",
)
LOAN_STATUSES = (
    (REQUESTED, "Requested"),
    (AUTHORIZED, "Authorized, nothing sent"),
    (ON_LOAN, "On loan"),
    (OVERDUE, "Overdue"),
    (RETURNED_ALL, "Returned"),
    (CANCELLED, "Cancelled"),
)
STATUS_LABELS = dict(LOAN_STATUSES)
ON_LOAN_LABEL = "On loan"


def _out():
    return Exists(LoanItem.objects.filter(loan_id=OuterRef("pk"), returned_at__isnull=True))


def _sent():
    return Exists(LoanItem.objects.filter(loan_id=OuterRef("pk")))


def loan_status(key, today):
    """The condition on loans_of rows that a loan has status `key` on the laboratory date
    `today`. A loan is overdue from the day after its return date while an item is still out."""
    live = Q(cancelled_at__isnull=True)
    return {
        REQUESTED: live & Q(authorized_at__isnull=True),
        AUTHORIZED: live & Q(authorized_at__isnull=False, sent=False),
        ON_LOAN: live & Q(out=True, due_on__gte=today),
        OVERDUE: live & Q(out=True, due_on__lt=today),
        RETURNED_ALL: live & Q(sent=True, out=False),
        CANCELLED: Q(cancelled_at__isnull=False),
    }[key]


def loans_of(user):
    """Every loan of a case this staff member may open (cancelled cases included, as the case's
    own page reads them), each with `out` (an item still out) and `sent` (anything sent)."""
    require_staff(user)
    return Loan.objects.filter(case_id__in=case_records(user)).annotate(out=_out(), sent=_sent())


def status_of(loan, today):
    """The status key of one loan read through loans_of."""
    if loan.cancelled_at is not None:
        return CANCELLED
    if loan.authorized_at is None:
        return REQUESTED
    if loan.out:
        return OVERDUE if loan.due_on < today else ON_LOAN
    return RETURNED_ALL if loan.sent else AUTHORIZED


def on_loan(blocks, slides):
    """{(kind, pk): loan id} for these block and slide ids that are out on a loan now."""
    if not blocks and not slides:
        return {}
    return {
        (Kind.BLOCK, block) if block else (Kind.SLIDE, slide): loan
        for loan, block, slide in LoanItem.objects.filter(
            Q(block_id__in=blocks) | Q(slide_id__in=slides), returned_at__isnull=True
        ).values_list("loan_id", "block_id", "slide_id")
    }


@dataclass(frozen=True)
class LoanRow:
    """One block or slide sent out on a loan, with who sent it and, once back, who received it."""

    item: Item
    record: LoanItem
    sent_by: str
    returned_by: str


@dataclass(frozen=True)
class LoanPage:
    loan: Loan
    case_number: str
    patient_id: int
    status: str
    rows: tuple
    history: tuple
    names: dict
    can_change: bool
    signed_out: bool = False  # whether the case is signed out (and not cancelled): items can go
    case_cancelled: bool = False

    @property
    def status_label(self):
        return STATUS_LABELS[self.status]

    @property
    def out(self):
        return [row for row in self.rows if row.record.is_out]

    @property
    def can_send(self):
        return (
            self.can_change
            and self.signed_out
            and self.status in (AUTHORIZED, ON_LOAN, OVERDUE, RETURNED_ALL)
        )

    @property
    def can_cancel(self):
        return self.can_change and self.status in (REQUESTED, AUTHORIZED)


LOAN_EVENTS = {
    "archive.loan_requested": "Retrieval requested",
    "archive.loan_authorized": "Loan recorded",
    "archive.loan_cancelled": "Request cancelled",
    "archive.loan_item_sent": "Sent out",
    "archive.loan_item_returned": "Returned",
}


def _loan_history(loan, items, labels):
    condition = Q(object_type=Loan._meta.label_lower, object_id=str(loan.pk))
    if items:
        condition |= Q(
            object_type=LoanItem._meta.label_lower, object_id__in=[str(row.pk) for row in items]
        )
    entries = []
    for event in (
        AuditEvent.objects.filter(condition).select_related("actor").order_by("occurred_at", "id")
    ):
        after = event.after or {}
        key = (
            (Kind.BLOCK, after.get("block"))
            if after.get("block")
            else (Kind.SLIDE, after.get("slide"))
        )
        entries.append(
            {
                "title": LOAN_EVENTS.get(event.action, "Changed"),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "detail": labels.get(key, ""),
            }
        )
    return tuple(entries)


def loan_page(user, pk, today):
    loan = (
        loans_of(user)
        .select_related("case", "requested_by", "authorized_by", "cancelled_by")
        .get(pk=pk)
    )
    records = list(
        LoanItem.objects.filter(loan=loan)
        .select_related("sent_by", "returned_by")
        .order_by("sent_at", "pk")
    )
    items = items_of(records)
    labels = {
        (Kind.BLOCK, row.block_id) if row.block_id else (Kind.SLIDE, row.slide_id): items[
            row.pk
        ].identifier
        for row in records
    }
    return LoanPage(
        loan,
        loan.case.number,
        loan.case.patient_id,
        status_of(loan, today),
        tuple(
            LoanRow(
                items[row.pk],
                row,
                name_of(row.sent_by),
                name_of(row.returned_by) if row.returned_by_id else "",
            )
            for row in records
        ),
        _loan_history(loan, records, labels),
        {
            "requested_by": name_of(loan.requested_by),
            "authorized_by": name_of(loan.authorized_by) if loan.authorized_by_id else "",
            "cancelled_by": name_of(loan.cancelled_by) if loan.cancelled_by_id else "",
        },
        can_file(user),
        Case.objects.filter(signed_out(), pk=loan.case_id, cancelled_at__isnull=True).exists(),
        loan.case.cancelled_at is not None,
    )


# --- Disposal -----------------------------------------------------------------------------------

DISPOSED_LABEL = "Disposed of"
AUTHORIZED_LABEL = "Authorized for disposal"


def disposal_states(blocks, slides):
    """{(kind, pk): "Disposed of" or "Authorized for disposal"} for these block and slide ids in
    a disposal that is not cancelled."""
    if not blocks and not slides:
        return {}
    return {
        (Kind.BLOCK, block) if block else (Kind.SLIDE, slide): (
            DISPOSED_LABEL if recorded else AUTHORIZED_LABEL
        )
        for block, slide, recorded in DisposalItem.objects.filter(
            Q(block_id__in=blocks) | Q(slide_id__in=slides), released=False
        ).values_list("block_id", "slide_id", "disposal__recorded_at")
    }


# Status keys of a disposal with their labels: the Status filter of Disposals and the disposal's
# page use the same conditions (disposal_status).
D_AUTHORIZED, D_DISPOSED, D_CANCELLED = "authorized", "disposed", "cancelled"
DISPOSAL_STATUSES = (
    (D_AUTHORIZED, "Authorized"),
    (D_DISPOSED, "Disposed of"),
    (D_CANCELLED, "Cancelled"),
)
DISPOSAL_LABELS = dict(DISPOSAL_STATUSES)


def disposal_status(key):
    return {
        D_AUTHORIZED: Q(recorded_at__isnull=True, cancelled_at__isnull=True),
        D_DISPOSED: Q(recorded_at__isnull=False),
        D_CANCELLED: Q(cancelled_at__isnull=False),
    }[key]


def disposal_status_of(disposal):
    if disposal.cancelled_at is not None:
        return D_CANCELLED
    return D_DISPOSED if disposal.recorded_at is not None else D_AUTHORIZED


def disposals_of(user):
    """Every disposal, each with `item_count`: every staff role reads them. A disposal's items
    may belong to many cases; the list shows counts only."""
    require_staff(user)
    return Disposal.objects.annotate(item_count=Count("items"))


@dataclass(frozen=True)
class DisposalRow:
    """One block or slide of a disposal, with its retain-until date and, while it is filed, its
    box."""

    item: Item
    record: DisposalItem
    filing: Filing | None


@dataclass(frozen=True)
class DisposalPage:
    disposal: Disposal
    status: str
    rows: tuple
    history: tuple
    names: dict
    can_record: bool
    can_cancel: bool

    @property
    def status_label(self):
        return DISPOSAL_LABELS[self.status]

    @property
    def blocks(self):
        return sum(1 for row in self.rows if row.item.kind == Kind.BLOCK)

    @property
    def slides(self):
        return sum(1 for row in self.rows if row.item.kind == Kind.SLIDE)


DISPOSAL_EVENTS = {
    "archive.disposal_authorized": "Disposal authorized",
    "archive.disposal_recorded": "Disposal recorded",
    "archive.disposal_cancelled": "Disposal cancelled",
}


def _disposal_history(disposal):
    return tuple(
        {
            "title": DISPOSAL_EVENTS.get(event.action, "Changed"),
            "at": event.occurred_at,
            "actor": event.actor,
            "reason": event.reason,
        }
        for event in AuditEvent.objects.filter(
            object_type=Disposal._meta.label_lower, object_id=str(disposal.pk)
        )
        .select_related("actor")
        .order_by("occurred_at", "id")
    )


def disposal_page(user, pk):
    from .permissions import can_authorize_disposal

    disposal = (
        disposals_of(user).select_related("authorized_by", "disposed_by", "cancelled_by").get(pk=pk)
    )
    records = list(DisposalItem.objects.filter(disposal=disposal).order_by("pk"))
    items = items_of(records)
    filings = {
        (Kind.BLOCK, f.block_id) if f.block_id else (Kind.SLIDE, f.slide_id): f
        for f in Filing.objects.filter(
            Q(block_id__in=[row.block_id for row in records if row.block_id])
            | Q(slide_id__in=[row.slide_id for row in records if row.slide_id]),
            ended_at__isnull=True,
        ).select_related("box")
    }
    rows = sorted(
        (
            DisposalRow(
                items[row.pk],
                row,
                filings.get(
                    (Kind.BLOCK, row.block_id) if row.block_id else (Kind.SLIDE, row.slide_id)
                ),
            )
            for row in records
        ),
        key=lambda row: row.item.identifier,
    )
    status = disposal_status_of(disposal)
    return DisposalPage(
        disposal,
        status,
        tuple(rows),
        _disposal_history(disposal),
        {
            "authorized_by": name_of(disposal.authorized_by),
            "disposed_by": name_of(disposal.disposed_by) if disposal.disposed_by_id else "",
            "cancelled_by": name_of(disposal.cancelled_by) if disposal.cancelled_by_id else "",
        },
        status == D_AUTHORIZED and can_file(user),
        status == D_AUTHORIZED and can_authorize_disposal(user),
    )
