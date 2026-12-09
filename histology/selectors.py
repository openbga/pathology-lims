"""Reads of grossing records and blocks for pages and for the items built on them.

Who may read them is who may read the case (cases.selectors.readable_cases: every staff role, no
client portal account). Pages get projections, never a model instance that could reach the
patient.

For a caller in another app (the microtomy queue of "Cut slides and order stains on them"):

- grossing_queue(user) -> the cases `user` may read that have a part not grossed yet;
- part_grossings(user, case_id) -> {part id: GrossingRow} for the case's grossed parts;
- case_blocks(user, case_id) -> BlockRow list in part letter and number order, withdrawn ones too;
- readable_blocks(user) -> the Block queryset `user` may read (withdrawn ones too; filter
  `withdrawn_at__isnull=True` for blocks that can still be cut).
"""

from dataclasses import dataclass

from django.db.models import Count, Exists, F, OuterRef, Q, Window
from django.db.models.functions import RowNumber

from attachments.models import Attachment
from cases.models import Part
from cases.selectors import readable_cases

from .models import Block, Grossing, Submission, block_code, block_label
from .status import not_grossed_parts


def _person(first, last, username):
    return " ".join(part for part in (first, last) if part) or (username or "")


# --- The grossing queue -------------------------------------------------------------------------


def grossing_queue(user):
    """Cases with at least one part not grossed, as queue rows: dicts with the case's number,
    type, organization, priority, receipt and its parts to gross. `queue_rank` orders them by
    priority (the laboratory's order of its priorities) and then by when they were received,
    oldest first."""
    from cases.models import Case

    return (
        Case.objects.filter(pk__in=readable_cases(user))
        .filter(Exists(not_grossed_parts()))
        .annotate(
            part_count=Count("parts", distinct=True),
            to_gross=Count("parts", filter=Q(parts__grossing__isnull=True), distinct=True),
            queue_rank=Window(
                RowNumber(), order_by=[F("priority__position").asc(), F("received_at").asc(), "pk"]
            ),
        )
        .values(
            "part_count",
            "to_gross",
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
                created_at=row["created_at"],
                created_by=_person(
                    row["created_by__first_name"],
                    row["created_by__last_name"],
                    row["created_by__username"],
                ),
                withdrawn=row["withdrawn_at"] is not None,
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
            )
        )
    return rows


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


def microtomy_queue(user):
    """Blocks that are not withdrawn and have no slide yet, as queue rows: the case's number,
    priority and receipt, the block's identifier and what it holds. `queue_rank` orders them by
    the case's priority, then its receipt (oldest first), then the part's letter and block number.
    No patient."""
    from .models import Slide

    return (
        readable_blocks(user)
        .filter(withdrawn_at__isnull=True)
        .exclude(Exists(Slide.objects.filter(block_id=OuterRef("pk"))))
        .annotate(
            queue_rank=Window(
                RowNumber(),
                order_by=[
                    F("part__case__priority__position").asc(),
                    F("part__case__received_at").asc(),
                    F("part__case_id").asc(),
                    F("part__sequence").asc(),
                    F("number").asc(),
                ],
            )
        )
        .values(
            "queue_rank",
            "number",
            "content_note",
            block_pk=F("pk"),
            case_pk=F("part__case_id"),
            case_number=F("part__case__number"),
            case_is_demonstration=F("part__case__is_demonstration"),
            designator=F("part__designator"),
            priority_name=F("part__case__priority__name"),
            received=F("part__case__received_at"),
        )
    )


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
    stain: (
        str  # as the catalog revision the slide was cut with holds it: "Hematoxylin and eosin (HE)"
    )
    cut_at: object
    cut_by: str


def _stain_text(data):
    """The stain a revision froze, as "Name (CODE)"; "" for an unstained slide."""
    if not data:
        return ""
    stain = data.get("stain") or {}
    return f"{stain.get('name', '')} ({stain.get('code', '')})"


def case_slides(user, case_id):
    """The slides of the case: by part letter, the part's own preparations first, then by block
    number and slide number."""
    from .models import Slide, SlideKind, slide_code, slide_label

    rows = []
    for row in (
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
            "stain_revision__data",
            "cut_at",
            "cut_by__first_name",
            "cut_by__last_name",
            "cut_by__username",
        )
    ):
        rows.append(
            SlideRow(
                pk=row["pk"],
                part_pk=row["part_id"],
                block_pk=row["block_id"],
                code=slide_code(row["part__designator"], row["block__number"], row["number"]),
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
                cut_at=row["cut_at"],
                cut_by=_person(
                    row["cut_by__first_name"], row["cut_by__last_name"], row["cut_by__username"]
                ),
            )
        )
    return rows
