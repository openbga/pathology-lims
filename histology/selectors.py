"""Reads of grossing records and blocks for pages and for the items built on them.

Who may read them is who may read the case (cases.selectors.readable_cases: every staff role, no
client portal account). Pages get projections, never a model instance that could reach the
patient.

For a caller in another app (the microtomy queue of "Cut slides and order stains on them"):

- grossing_queue(user) -> the cases `user` may read that still require grossing;
- part_grossings(user, case_id) -> {part id: GrossingRow} for the case's grossed parts;
- case_blocks(user, case_id) -> BlockRow list in part letter and number order, withdrawn ones too;
- readable_blocks(user) -> the Block queryset `user` may read (withdrawn ones too; filter
  `withdrawn_at__isnull=True` for blocks that can still be cut);
- case_slides(user, case_id) -> SlideRow list with each slide's steps (stained, checked, rejected,
  cut again), and case_send_backs(user, case_id) -> the times the case was sent back;
- microtomy_queue(user) and staining_queue(user) -> the histology queues' rows;
- grossing_cases(user), microtomy_blocks(user) and staining_cases(user) -> the same queues'
  records as Case and Block rows, before the rows are shaped for the page: a count of the queue
  (the dashboard, histology.dashboard) starts from these and the queue's filters
  (histology.queues), as the queue's page does.
"""

from dataclasses import dataclass

from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Value, Window
from django.db.models.functions import Coalesce, RowNumber

from attachments.models import Attachment
from cases.models import Part
from cases.selectors import open_cases, readable_cases
from referrals.guards import is_out
from requisitions.status import holds
from stain_runs.eligibility import Control
from stain_runs.permissions import can_stain

from .models import Block, Grossing, SlideKind, Submission, block_code, block_label
from .permissions import can_check
from .status import awaiting_grossing


def _person(first, last, username):
    return " ".join(part for part in (first, last) if part) or (username or "")


# --- The grossing queue -------------------------------------------------------------------------


def grossing_cases(user):
    """The open cases `user` may read (cases.selectors.open_cases) with a part to gross:
    the grossing queue's records, as Case rows (the dashboard counts these through the queue's own
    filters)."""
    from cases.models import Case

    return Case.objects.filter(pk__in=open_cases(user)).filter(awaiting_grossing())


def grossing_queue(user):
    """Cases requiring grossing, as queue rows: dicts with the case's number,
    type, organization, priority, receipt and its parts to gross. `queue_rank` orders them by
    priority (the laboratory's order of its priorities) and then by when they were received,
    oldest first."""
    return (
        grossing_cases(user)
        .annotate(
            part_count=Count("parts", distinct=True),
            remaining_parts=Count(
                "parts",
                filter=Q(parts__rejection__isnull=True, parts__containers__isnull=False),
                distinct=True,
            ),
            to_gross=Count(
                "parts",
                filter=Q(
                    parts__grossing__isnull=True,
                    parts__rejection__isnull=True,
                    parts__containers__isnull=False,
                ),
                distinct=True,
            ),
            holding=Exists(holds(OuterRef("pk"))),
            queue_rank=Window(
                RowNumber(), order_by=[F("priority__position").asc(), F("received_at").asc(), "pk"]
            ),
        )
        .values(
            "part_count",
            "remaining_parts",
            "to_gross",
            "holding",
            "queue_rank",
            case_pk=F("pk"),
            case_number=F("number"),
            case_is_demonstration=F("is_demonstration"),
            type_name=F("case_type__name"),
            client_name=F("client__name"),
            priority_name=F("priority__name"),
            received=F("received_at"),
        )
    )


# --- A case's grossing --------------------------------------------------------------------------


@dataclass(frozen=True)
class GrossingRow:
    pk: int
    part_pk: int
    description: str
    submission: str
    submission_label: str
    tissue_kept: bool
    inking: str
    decalcification: str
    grossed_at: object
    grossed_by: str
    revision: int
    photographs: tuple


@dataclass(frozen=True)
class BlockRow:
    pk: int
    part_pk: int
    code: str  # A1
    label: str  # S26-000123-A1
    number: int
    content_note: str
    created_at: object
    created_by: str
    withdrawn: bool
    withdrawn_at: object
    withdrawn_by: str
    withdrawn_reason: str
    revision: int
    part_rejected: bool = False
    out: bool = False
    received: bool = False


def _photographs(grossing_ids):
    """The gross photographs of these grossing records, numbered per record, never by file name."""
    found = {}
    for file in (
        Attachment.objects.filter(
            owner_type="histology.grossing", owner_id__in=[str(pk) for pk in grossing_ids]
        )
        .order_by("uploaded_at", "pk")
        .values("pk", "owner_id", "content_type", "size", "uploaded_at", "withdrawn_at")
    ):
        rows = found.setdefault(int(file["owner_id"]), [])
        rows.append(
            {
                "pk": file["pk"],
                "label": f"Photograph {len(rows) + 1}",
                "content_type": file["content_type"],
                "size": file["size"],
                "uploaded_at": file["uploaded_at"],
                "withdrawn": file["withdrawn_at"] is not None,
            }
        )
    return found


def part_grossings(user, case_id):
    """The grossing records of the case's parts, by part id."""
    rows = list(
        Grossing.objects.filter(part__case__in=readable_cases(user).filter(pk=case_id)).values(
            "pk",
            "part_id",
            "description",
            "submission",
            "tissue_kept",
            "inking",
            "decalcification",
            "grossed_at",
            "grossed_by__first_name",
            "grossed_by__last_name",
            "grossed_by__username",
            "revision",
        )
    )
    photographs = _photographs([row["pk"] for row in rows])
    return {
        row["part_id"]: GrossingRow(
            pk=row["pk"],
            part_pk=row["part_id"],
            description=row["description"],
            submission=row["submission"],
            submission_label=Submission(row["submission"]).label,
            tissue_kept=row["tissue_kept"],
            inking=row["inking"],
            decalcification=row["decalcification"],
            grossed_at=row["grossed_at"],
            grossed_by=_person(
                row["grossed_by__first_name"],
                row["grossed_by__last_name"],
                row["grossed_by__username"],
            ),
            revision=row["revision"],
            photographs=tuple(photographs.get(row["pk"], ())),
        )
        for row in rows
    }


def readable_blocks(user):
    return Block.objects.filter(part__case__in=readable_cases(user))


def case_blocks(user, case_id):
    """The blocks of the case, by part letter and number, withdrawn ones included."""
    rows = []
    for row in (
        readable_blocks(user)
        .filter(part__case_id=case_id)
        .order_by("part__sequence", "number")
        .values(
            "pk",
            "part_id",
            "part__designator",
            "part__case__number",
            "number",
            "content_note",
            "received",
            "created_at",
            "created_by__first_name",
            "created_by__last_name",
            "created_by__username",
            "withdrawn_at",
            "withdrawn_by__first_name",
            "withdrawn_by__last_name",
            "withdrawn_by__username",
            "withdrawn_reason",
            "revision",
            out=is_out("block"),
            part_rejected=Q(part__rejection__isnull=False),
        )
    ):
        rows.append(
            BlockRow(
                pk=row["pk"],
                part_pk=row["part_id"],
                code=block_code(row["part__designator"], row["number"]),
                label=block_label(
                    row["part__case__number"], row["part__designator"], row["number"]
                ),
                number=row["number"],
                content_note=row["content_note"],
                received=row["received"],
                created_at=row["created_at"],
                created_by=_person(
                    row["created_by__first_name"],
                    row["created_by__last_name"],
                    row["created_by__username"],
                ),
                withdrawn=row["withdrawn_at"] is not None,
                out=row["out"],
                withdrawn_at=row["withdrawn_at"],
                withdrawn_by=_person(
                    row["withdrawn_by__first_name"],
                    row["withdrawn_by__last_name"],
                    row["withdrawn_by__username"],
                )
                if row["withdrawn_at"]
                else "",
                withdrawn_reason=row["withdrawn_reason"],
                revision=row["revision"],
                part_rejected=row["part_rejected"],
            )
        )
    return rows


def uncut_blocks(blocks, slides):
    """Blocks that can still take their first slides, from a case page's reading."""
    cut = {slide.block_pk for slide in slides}
    return [
        block
        for block in blocks
        if not block.withdrawn and not block.part_rejected and block.pk not in cut
    ]


def next_block_number(user, case_id, part_id):
    """The number the part's next block would take now (shown on the form that adds blocks, and
    sent back with it: histology.services.add_blocks refuses when it has moved)."""
    highest = (
        readable_blocks(user)
        .filter(part__case_id=case_id, part_id=part_id)
        .order_by("-number")
        .values_list("number", flat=True)
        .first()
    )
    return (highest or 0) + 1


def part_of_case(user, case_id, part_id):
    """The part `part_id` of case `case_id` as (pk, designator, label), or None when it is not a
    part of that case or the case is not readable."""
    row = (
        Part.objects.filter(case__in=readable_cases(user).filter(pk=case_id), pk=part_id)
        .values("pk", "designator", "case__number")
        .first()
    )
    if row is None:
        return None
    return row["pk"], row["designator"], f"{row['case__number']}-{row['designator']}"


# --- Microtomy ----------------------------------------------------------------------------------


def without_slides():
    """On Block: no linked slide is recorded."""
    from .models import Slide

    return ~Q(Exists(Slide.objects.filter(block_id=OuterRef("pk"))))


def received_without_review_slide():
    """A rejected or set-aside slide cannot cover its received block."""
    from .models import Slide

    usable = Slide.objects.filter(block_id=OuterRef("pk"), rejected_at=None).exclude(
        kind=SlideKind.UNSTAINED
    )
    return Q(received=True) & ~Q(Exists(usable))


def with_slides_to_cut_again():
    """On Block: a slide cut from it was rejected to be cut again and has not been cut again."""
    from .models import Slide
    from .status import waiting_to_be_cut_again

    return Exists(Slide.objects.filter(block_id=OuterRef("pk")).filter(waiting_to_be_cut_again()))


def microtomy_blocks(user):
    """The blocks of open cases `user` may read (cases.selectors.open_cases) that wait at
    microtomy: active blocks with no slide, received blocks without a linked slide eligible for
    review, and blocks with a requested recut. The microtomy queue's records, as Block rows."""
    return (
        Block.objects.filter(part__case__in=open_cases(user))
        .filter(withdrawn_at__isnull=True, part__rejection__isnull=True)
        .filter(without_slides() | received_without_review_slide() | Q(with_slides_to_cut_again()))
    )


def microtomy_queue(user):
    """Show each waiting block's identifier, contents and whether a recut is due (`cut_again`),
    with the case's number, priority and receipt. `queue_rank` orders by case priority, then
    receipt (oldest first), then part letter and block number. No patient."""
    return (
        microtomy_blocks(user)
        .annotate(
            cut_again=with_slides_to_cut_again(),
            queue_rank=Window(
                RowNumber(),
                order_by=[
                    F("part__case__priority__position").asc(),
                    F("part__case__received_at").asc(),
                    F("part__case_id").asc(),
                    F("part__sequence").asc(),
                    F("number").asc(),
                ],
            ),
        )
        .values(
            "queue_rank",
            "number",
            "content_note",
            "received",
            "cut_again",
            block_pk=F("pk"),
            case_pk=F("part__case_id"),
            case_number=F("part__case__number"),
            case_is_demonstration=F("part__case__is_demonstration"),
            designator=F("part__designator"),
            priority_name=F("part__case__priority__name"),
            received_at=F("part__case__received_at"),
        )
    )


@dataclass(frozen=True)
class SlideOrder:
    pk: int
    number: str


@dataclass(frozen=True)
class SlideRow:
    pk: int
    part_pk: int
    block_pk: int | None
    code: str  # A1-1, or A-1 for a part's preparation
    label: str  # S26-000123-A1-1
    number: int
    kind: str
    kind_label: str
    # As the catalog revision the slide was cut with holds it: "Hematoxylin and eosin (HE)".
    stain: str
    stain_id: int | None  # the stain (not the revision), offered when the slide is cut again
    cut_at: object
    cut_by: str
    stained_at: object = None
    stained_by: str = ""
    checked_at: object = None
    checked_by: str = ""
    rejected_at: object = None
    rejected_by: str = ""
    rejected_reason: str = ""
    to_cut_again: bool = False
    replaces: str = ""  # the code of the rejected slide this one was cut again in place of
    replaced_by: str = ""  # the code of the slide cut again in place of this one
    revision: int = 1
    part_rejected: bool = False
    control: Control | None = None
    order: SlideOrder | None = None
    out: bool = False
    block_out: bool = False
    order_source_out: bool = False
    order_source_returned: bool = False
    image: object = None  # its link in force, on pages that read it (external_systems.selectors)

    @property
    def rejection_blocked(self):
        return self.out or self.order_source_out or self.order_source_returned

    @property
    def can_check(self):
        """Actionable now. The outstanding count still includes blocked slides."""
        return (
            self.to_check
            and not self.out
            and not self.block_out
            and not (self.control and self.control.blocked)
        )

    @property
    def unstained(self):
        return self.kind == SlideKind.UNSTAINED

    @property
    def outside(self):
        """Received with no local stain request."""
        return self.kind == SlideKind.RECEIVED and self.stain_id is None

    @property
    def recut_source(self):
        return self.kind != SlideKind.RECEIVED or self.block_pk is not None

    @property
    def rejected(self):
        return self.rejected_at is not None

    @property
    def to_stain(self):
        return (
            not self.part_rejected
            and not self.unstained
            and not self.outside
            and self.stained_at is None
            and not self.rejected
        )

    @property
    def to_check(self):
        return (
            not self.part_rejected
            and self.stained_at is not None
            and self.checked_at is None
            and not self.rejected
        )

    @property
    def awaiting_cut_again(self):
        return (
            not self.part_rejected and self.rejected and self.to_cut_again and not self.replaced_by
        )

    @property
    def step(self):
        """Where the slide stands, in words."""
        if self.part_rejected and not self.checked_at and not self.rejected:
            return "Part rejected"
        if self.rejected:
            if self.awaiting_cut_again:
                return "Rejected, to cut again"
            if self.replaced_by:
                return f"Rejected, cut again as {self.replaced_by}"
            if self.part_rejected and self.to_cut_again:
                return "Rejected, recut stopped after part rejection"
            return "Rejected, not cut again"
        if self.outside:
            return "Received for review"
        if self.unstained:
            return "Unstained, kept in histology"
        if self.checked_at is not None:
            return "Checked"
        if self.stained_at is not None:
            return "Stained, to check"
        if self.kind == SlideKind.RECEIVED:
            return "Received, to stain"
        return "Cut, to stain"

    @property
    def step_tone(self):
        if self.part_rejected:
            return "neutral"
        if self.rejected:
            return "warning" if self.awaiting_cut_again else "neutral"
        if self.unstained or self.outside:
            return "neutral"
        return "success" if self.checked_at is not None else "info"


def control_links(user, controls):
    """Case readers see their own slide history. Offer a run link only if its roster is readable."""
    from stain_runs.selectors import readable_run_ids

    can_start = can_stain(user)
    return {
        "can_start_run": can_start,
        "control_run_ids": (
            readable_run_ids(
                user, {visit.run_id for control in controls if control for visit in control.history}
            )
            if can_start
            else set()
        ),
    }


def _stain_text(data):
    """The stain a revision froze, as "Name (CODE)"; "" for an unstained slide."""
    if not data:
        return ""
    stain = data.get("stain") or {}
    return f"{stain.get('name', '')} ({stain.get('code', '')})"


def _who(row, prefix):
    if row[f"{prefix}_at"] is None:
        return ""
    names = (row[f"{prefix}_by__{name}"] for name in ("first_name", "last_name", "username"))
    return _person(*names)


def _people(prefix):
    names = ("first_name", "last_name", "username")
    return (f"{prefix}_at", *(f"{prefix}_by__{name}" for name in names))


def _slide_orders(user, case_id):
    """Only the current output of each open order. Fetch all links together."""
    from further_work.models import EventKind, order_number
    from further_work.status import outstanding

    orders = outstanding().filter(
        case_id=case_id,
        case_id__in=readable_cases(user),
        target=None,
        events__kind=EventKind.OUTPUT,
        events__slide__replacement=None,
    )
    return {
        slide: SlideOrder(pk, order_number(number, sequence))
        for slide, pk, number, sequence in orders.values_list(
            "events__slide_id", "pk", "case__number", "sequence"
        )
    }


def _order_sources():
    """Match the output links that rejecting the slide would reopen, including completed work."""
    from further_work.links import source_returned
    from further_work.models import EventKind, Order

    linked = Order.objects.filter(
        case_id=OuterRef("part__case_id"),
        events__kind=EventKind.OUTPUT,
        events__slide_id=OuterRef("pk"),
    ).exclude(events__kind=EventKind.CANCELLED)
    out = is_out("block", "block_id") | is_out("slide", "slide_id")
    return Exists(linked.filter(out)), Exists(linked.filter(source_returned()))


def case_slides(user, case_id, *, with_orders=False, with_rejection=False):
    """The slides of the case, with their steps: by part letter, the part's own preparations
    first, then by block number and slide number."""
    from stain_runs.selectors import case_controls

    from .models import Slide, slide_code, slide_label

    order_source_out = order_source_returned = Value(False)
    if with_rejection and can_check(user):
        order_source_out, order_source_returned = _order_sources()
    found = list(
        Slide.objects.filter(part__case__in=readable_cases(user).filter(pk=case_id))
        .order_by("part__sequence", F("block__number").asc(nulls_first=True), "number")
        .values(
            "pk",
            "part_id",
            "block_id",
            "block__number",
            "part__designator",
            "part__case__number",
            "number",
            "kind",
            "stain_revision__stain_id",
            "stain_revision__data",
            "cut_by__first_name",
            "cut_by__last_name",
            "cut_by__username",
            "stained_by__first_name",
            "stained_by__last_name",
            "stained_by__username",
            "checked_by__first_name",
            "checked_by__last_name",
            "checked_by__username",
            "rejected_by__first_name",
            "rejected_by__last_name",
            "rejected_by__username",
            "cut_at",
            "stained_at",
            "checked_at",
            "rejected_at",
            "rejected_reason",
            "to_cut_again",
            "replaces_id",
            "revision",
            out=is_out("slide"),
            block_out=is_out("block", "block_id"),
            order_source_out=order_source_out,
            order_source_returned=order_source_returned,
            part_rejected=Q(part__rejection__isnull=False),
        )
    )
    controls = case_controls(user, case_id) if found else {}
    orders = _slide_orders(user, case_id) if with_orders and found else {}
    codes = {
        row["pk"]: slide_code(row["part__designator"], row["block__number"], row["number"])
        for row in found
    }
    replaced_by = {row["replaces_id"]: codes[row["pk"]] for row in found if row["replaces_id"]}
    rows = []
    for row in found:
        rows.append(
            SlideRow(
                pk=row["pk"],
                control=controls.get(row["pk"]),
                order=orders.get(row["pk"]),
                part_pk=row["part_id"],
                block_pk=row["block_id"],
                out=row["out"],
                block_out=row["block_out"],
                order_source_out=row["order_source_out"],
                order_source_returned=row["order_source_returned"],
                part_rejected=row["part_rejected"],
                code=codes[row["pk"]],
                label=slide_label(
                    row["part__case__number"],
                    row["part__designator"],
                    row["block__number"],
                    row["number"],
                ),
                number=row["number"],
                kind=row["kind"],
                kind_label=SlideKind(row["kind"]).label,
                stain=_stain_text(row["stain_revision__data"]),
                stain_id=row["stain_revision__stain_id"],
                cut_at=row["cut_at"],
                cut_by=_who(row, "cut"),
                stained_at=row["stained_at"],
                stained_by=_who(row, "stained"),
                checked_at=row["checked_at"],
                checked_by=_who(row, "checked"),
                rejected_at=row["rejected_at"],
                rejected_by=_who(row, "rejected"),
                rejected_reason=row["rejected_reason"],
                to_cut_again=row["to_cut_again"],
                replaces=codes.get(row["replaces_id"], ""),
                replaced_by=replaced_by.get(row["pk"], ""),
                revision=row["revision"],
            )
        )
    return rows


def slide_by_identifier(slides, case_number, text):
    """The slide among `slides` (case_slides rows of one case) that `text` names: its identifier
    as printed (S26-000123-A1-1) or within the case (A1-1), as typed or scanned, any case of
    letters. Returns (row, None), or (None, a message) when it names no slide of this case."""
    typed = " ".join((text or "").split()).upper()
    if not typed:
        return None, "Type or scan a slide's identifier."
    prefix = f"{case_number.upper()}-"
    code = typed[len(prefix) :] if typed.startswith(prefix) else typed
    for row in slides:
        if row.code.upper() == code:
            return row, None
    if typed.startswith(prefix) or "-" not in typed or typed.count("-") < 2:
        return None, f"No slide {typed} in this case."
    return None, f"Slide {typed} is not a slide of this case. Check its label."


# --- Staining and checking ----------------------------------------------------------------------


def slides_of_case(condition):
    """On Case: the case has a slide that meets `condition` (a Q on Slide)."""
    from .models import Slide

    return Exists(Slide.objects.filter(part__case_id=OuterRef("pk")).filter(condition))


def sent_back():
    """On Case: it was sent back to histology and not marked ready again."""
    from .status import open_send_backs

    return Exists(open_send_backs())


def staining_cases(user):
    """The open cases `user` may read (cases.selectors.open_cases) with slides to stain, to check
    or to cut again, or sent back to histology: the staining queue's records, as Case rows."""
    from cases.models import Case

    from .status import waiting_for_check, waiting_for_staining, waiting_to_be_cut_again

    return Case.objects.filter(pk__in=open_cases(user)).filter(
        Q(slides_of_case(waiting_for_staining()))
        | Q(slides_of_case(waiting_for_check()))
        | Q(slides_of_case(waiting_to_be_cut_again()))
        | Q(sent_back())
    )


def staining_queue(user):
    """Cases with slides to stain, to check or to cut again, or sent back to histology, as queue
    rows with how many of each. `queue_rank` orders them by priority and then by when they were
    received, oldest first. No patient."""
    from .models import Slide
    from .status import waiting_for_check, waiting_for_staining, waiting_to_be_cut_again

    def counted(condition):
        return Coalesce(
            Subquery(
                Slide.objects.filter(part__case_id=OuterRef("pk"))
                .filter(condition)
                .values("part__case_id")
                .annotate(count=Count("pk"))
                .values("count")[:1]
            ),
            0,
        )

    return (
        staining_cases(user)
        .annotate(
            to_stain=counted(waiting_for_staining()),
            to_check=counted(waiting_for_check()),
            to_cut_again=counted(waiting_to_be_cut_again()),
            sent_back=sent_back(),
        )
        .annotate(
            queue_rank=Window(
                RowNumber(), order_by=[F("priority__position").asc(), F("received_at").asc(), "pk"]
            )
        )
        .values(
            "to_stain",
            "to_check",
            "to_cut_again",
            "sent_back",
            "queue_rank",
            case_pk=F("pk"),
            case_number=F("number"),
            case_is_demonstration=F("is_demonstration"),
            priority_name=F("priority__name"),
            received=F("received_at"),
        )
    )


@dataclass(frozen=True)
class SendBackRow:
    pk: int
    sent_at: object
    sent_by: str
    reason: str
    resolved_at: object
    resolved_by: str

    @property
    def is_open(self):
        return self.resolved_at is None


def case_send_backs(user, case_id):
    """The times the case was sent back to histology, oldest first."""
    from .models import SendBack

    return [
        SendBackRow(
            pk=row["pk"],
            sent_at=row["sent_at"],
            sent_by=_person(
                row["sent_by__first_name"], row["sent_by__last_name"], row["sent_by__username"]
            ),
            reason=row["reason"],
            resolved_at=row["resolved_at"],
            resolved_by=_who(row, "resolved"),
        )
        for row in SendBack.objects.filter(case__in=readable_cases(user).filter(pk=case_id))
        .order_by("sent_at", "pk")
        .values(
            "pk",
            "sent_at",
            "sent_by__first_name",
            "sent_by__last_name",
            "sent_by__username",
            "reason",
            *_people("resolved"),
        )
    ]
