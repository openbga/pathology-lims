"""Label choices and print history for one open case. No patient names or container text.

The page reads these under one_reading. The print transaction rebuilds the same choices after
the locks. An opaque token ties each checkbox to its reader, item, and the revisions and count
that reader saw. A selection can survive a change to an unrelated item on the same case.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db.models import Max, Q
from django.utils.crypto import salted_hmac

from cases.models import Case, Part
from cases.selectors import open_cases
from catalog.selectors import stain_as_frozen
from consultations.material import workflow
from consultations.return_guards import is_received, is_returned
from consultations.selectors import intake_evidence
from core.patient_information import may_view
from core.signoffs import name_of
from histology.models import Block, Slide, SlideKind, block_label, slide_label
from stations.models import Kind

from .models import LabelIssue, LabelKind, LabelLayout
from .permissions import require_manager, require_printer

TARGET = {
    LabelKind.CONTAINER: "part",
    LabelKind.CASSETTE: "block",
    LabelKind.SLIDE: "slide",
}
HISTORY_LIMIT = 20


def check_kind(kind):
    if not isinstance(kind, str) or kind not in LabelKind.values:
        raise ValidationError("Choose a label type.")


def _revisions():
    return LabelLayout.objects.select_related("actor").only(
        "kind",
        "revision",
        "width_mm",
        "height_mm",
        "barcode",
        "include_name",
        "reason",
        "is_demonstration",
        "created_at",
        "actor__first_name",
        "actor__last_name",
        "actor__username",
    )


def layouts(user):
    require_manager(user)
    latest = _revisions().order_by("kind", "-revision").distinct("kind")
    by_kind = {layout.kind: layout for layout in latest}
    return [by_kind.get(kind) or LabelLayout(kind=kind) for kind in LabelKind]


def current_layout(user, kind):
    """The settings the bench will use, including before first issuance."""
    require_printer(user)
    check_kind(kind)
    saved = LabelLayout.objects.filter(kind=kind).order_by("-revision").first()
    return saved or LabelLayout(kind=kind)


def layout_for(user, kind):
    require_manager(user)
    return current_layout(user, kind)


def layout_history(user, kind):
    require_manager(user)
    check_kind(kind)
    return list(_revisions().filter(kind=kind).order_by("-revision")[:HISTORY_LIMIT])


@dataclass(frozen=True)
class LabelItem:
    pk: int
    identifier: str
    stain: str
    pages: int
    issued: int
    token: str

    @property
    def reprints(self):
        return max(0, self.issued - 1)


@dataclass(frozen=True)
class IssueRow:
    identifier: str
    ordinal: int
    pages: int
    actor: str
    issued_at: datetime
    reason: str
    layout_revision: int
    include_name: bool


@dataclass(frozen=True)
class LabelOptions:
    layout: LabelLayout
    items: tuple[LabelItem, ...]
    history: tuple[IssueRow, ...]
    can_issue: bool


def case_for_labels(user, case_id):
    """Only facts that may appear in the print decision, never the patient or case model."""
    require_printer(user)
    if type(case_id) is not int or not 1 <= case_id < 2**63:
        raise Case.DoesNotExist
    return (
        open_cases(user)
        .annotate(consultation_workflow=workflow())
        .values(
            "pk",
            "number",
            "revision",
            "is_demonstration",
            "patient_id",
            "patient__revision",
            "patient__is_demonstration",
            "consultation_workflow",
        )
        .get(pk=case_id)
    )


def _issues(case_id, kind):
    target = TARGET[kind]
    part = "part" if target == "part" else f"{target}__part"
    return LabelIssue.objects.filter(**{f"{part}__case_id": case_id})


def _history(case_id, kind):
    entries = (
        _issues(case_id, kind)
        .select_related("actor", "layout")
        .only(
            "identifier",
            "ordinal",
            "pages",
            "issued_at",
            "reason",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "layout__revision",
            "layout__include_name",
        )
        .order_by("-issued_at", "-pk")[:HISTORY_LIMIT]
    )
    return tuple(
        IssueRow(
            entry.identifier,
            entry.ordinal,
            entry.pages,
            name_of(entry.actor),
            entry.issued_at,
            entry.reason,
            entry.layout.revision,
            entry.layout.include_name,
        )
        for entry in entries
    )


def _sources(case, kind):
    """Eligible items in part order. The slide's catalog revision is immutable."""
    # A hold can require new labels. A rejection ends work on the part and all its items.
    parts = Part.objects.filter(case_id=case["pk"], rejection__isnull=True)
    consultation = case["consultation_workflow"]
    if kind == LabelKind.CONTAINER:
        if consultation:
            parts = parts.filter(
                is_received(Kind.PART), ~is_returned(Kind.PART), containers__isnull=False
            )
        for part in (
            parts.select_related("case")
            .only(
                "designator",
                "containers",
                "revision",
                "case__number",
            )
            .order_by("sequence")
        ):
            yield part.pk, part.label, "", part.containers, part.revision
    elif kind == LabelKind.CASSETTE:
        blocks = (
            Block.objects.filter(part__in=parts, withdrawn_at__isnull=True)
            .select_related("part")
            .only("part__designator", "part__revision", "number", "revision")
            .order_by("part__sequence", "number")
        )
        if consultation:
            blocks = blocks.filter(
                Q(received=False) | Q(is_received(Kind.BLOCK)), ~is_returned(Kind.BLOCK)
            )
        for block in blocks:
            label = block_label(case["number"], block.part.designator, block.number)
            yield block.pk, label, "", 1, (block.part.revision, block.revision)
    else:
        slides = (
            Slide.objects.filter(
                part__in=parts,
                rejected_at__isnull=True,
                block__withdrawn_at__isnull=True,
            )
            .select_related("part", "block", "stain_revision")
            .only(
                "part__designator",
                "part__revision",
                "block__number",
                "stain_revision__sequence",
                "stain_revision__data",
                "number",
                "revision",
                "kind",
            )
            .order_by("part__sequence", "block__number", "number")
        )
        if consultation:
            slides = slides.filter(
                ~Q(kind=SlideKind.RECEIVED) | Q(is_received(Kind.SLIDE)),
                ~is_returned(Kind.SLIDE),
            )
        for slide in slides:
            block = slide.block.number if slide.block_id else None
            label = slide_label(case["number"], slide.part.designator, block, slide.number)
            if slide.stain_revision_id:
                stain = stain_as_frozen(slide.stain_revision).code
            else:
                stain = "External" if slide.kind == SlideKind.RECEIVED else "Unstained"
            yield slide.pk, label, stain, 1, (slide.part.revision, slide.revision)


def _items(user, case, layout):
    kind = layout.kind
    target = f"{TARGET[kind]}_id"
    counts = dict(
        _issues(case["pk"], kind)
        .values(target)
        .annotate(last=Max("ordinal"))
        .values_list(target, "last")
    )
    context = (
        user.pk,
        case["pk"],
        case["revision"],
        case["patient_id"],
        case["patient__revision"] if layout.include_name else None,
        str(kind),
        layout.revision,
    )
    if case["consultation_workflow"]:
        evidence = intake_evidence(user, case["pk"])
        if evidence is None:
            return
        context += (evidence,)
    for pk, identifier, stain, pages, revision in _sources(case, kind):
        issued = counts.get(pk, 0)
        evidence = (context, pk, revision, pages, issued)
        token = salted_hmac("labels.item", json.dumps(evidence), algorithm="sha256").hexdigest()
        yield LabelItem(pk, identifier, stain, pages, issued, token)


def case_items(user, case_id, layout):
    """The authorized case and its items from this reading or after the case lock."""
    case = case_for_labels(user, case_id)
    return case, tuple(_items(user, case, layout))


def label_options(user, case_id, kind):
    """What the bench may select on one case, plus the most recent issues of that type."""
    layout = current_layout(user, kind)
    _, items = case_items(user, case_id, layout)
    return LabelOptions(
        layout=layout,
        items=items,
        history=_history(case_id, kind),
        can_issue=bool(layout.pk) and (not layout.include_name or may_view(user)),
    )
