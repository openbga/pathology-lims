"""Further work projected from a scoped case, never a patient or a report body.

Call in the page's one_reading with its reading_account. The services read the
same choices and possible steps after locking the reviewed case and material.
"""

from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, Max, OuterRef, Prefetch, Q, Subquery

from archive.guards import is_disposed, is_gone, is_on_loan
from cases.models import Case, CaseCorrection, CorrectionKind
from cases.selectors import case_records, readable_cases
from cases.status import CANCELLED, with_status
from catalog.models import CaseKind, StainKind, StainRevision
from catalog.revisions import FrozenStain
from catalog.selectors import offered_marker_panels, offered_stains, stain_as_frozen
from consultations import material, return_guards
from consultations.return_models import ReturnLine
from core import access
from core.models import AccessKind
from core.signoffs import name_of
from custody.material import valid_id
from histology.checking import handoffs
from histology.models import Block, Slide, SlideKind, block_label, slide_label
from histology.permissions import can_check
from histology.status import READY_FOR_REVIEW
from referrals import guards
from reports.models import ReportVersion
from reports.stage import SIGNED_OUT
from signout.models import Assignment
from stain_runs.eligibility import RUN_KINDS
from stain_runs.models import Outcome

from . import evidence, links
from .models import Event, EventKind, Kind, Observation, Order, PanelOrder, order_number
from .permissions import responsible
from .status import FURTHER_WORK, work_count

LENT = "The source material is on loan. Record its return before {}."


def note(request, user, case_id):
    """An access record follows the patient of this reading, even across a later move."""
    patient_id = case_records(user).values_list("patient_id", flat=True).get(pk=case_id)
    access.note(request, AccessKind.HISTORY, target=Case(pk=case_id), patient_id=patient_id)


def _review_case(user, case_id, *, records=False):
    scope = case_records(user) if records else readable_cases(user)
    if not valid_id(case_id):
        return None
    latest = Assignment.objects.filter(case_id=OuterRef("pk")).order_by("-sequence")
    version = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    sent = ReturnLine.objects.filter(receipt__consultation_id=OuterRef("pk")).order_by("-pk")
    return (
        with_status(scope.filter(pk=case_id))
        .annotate(
            consultation_workflow=material.workflow(),
            assignment_id=Subquery(latest.values("pk")[:1]),
            assignee=Subquery(latest.values("pathologist_id")[:1]),
            version_id=Subquery(version.values("pk")[:1]),
            last_return=Subquery(sent.values("pk")[:1]),
        )
        .values_list(
            "pk",
            "number",
            "status",
            "revision",
            "case_type__kind",
            "case_type__revision",
            "consultation_workflow",
            "assignment_id",
            "assignee",
            "version_id",
            "last_return",
            "patient_id",
            named=True,
        )
        .first()
    )


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    part_id: int
    block_id: int | None
    slide_id: int | None
    designator: str
    part_revision: int
    procedure_id: int | None
    procedure_code: str | None
    procedure_name: str | None
    procedure_revision: int | None


@dataclass(frozen=True)
class Revision:
    pk: int
    stain: FrozenStain


@dataclass(frozen=True)
class Reference:
    pk: int
    number: str


@dataclass(frozen=True)
class Panel:
    pk: int
    code: str
    name: str
    sequence: int
    members: tuple[Revision, ...]
    token: str


@dataclass(frozen=True)
class Options:
    case_id: int
    case_number: str
    signed: bool
    token: str
    sources: tuple[Source, ...]
    revisions: tuple[Revision, ...]
    targets: tuple[Reference, ...]
    replacements: tuple[Reference, ...]
    panels: tuple[Panel, ...]


def _source_rows(case_id, *, include_out=False):
    """The blocks and slides an order can name. A slide needs its block too, because the new output
    is cut from it: neither may be lent or disposed of, and once the case is signed out neither
    may be out on a send-out."""
    procedure = (
        "part__procedure_id",
        "part__procedure__code",
        "part__procedure__name",
        "part__procedure__revision",
    )
    blocks = (
        Block.objects.filter(part__case_id=case_id, part__rejection=None, withdrawn_at=None)
        .order_by("part__sequence", "number")
        .values_list(
            "pk", "part_id", "part__designator", "number", "part__revision", "revision", *procedure
        )
    )
    slides = (
        Slide.objects.filter(
            part__case_id=case_id, part__rejection=None, rejected_at=None, block__withdrawn_at=None
        )
        .exclude(kind=SlideKind.RECEIVED, block=None)
        .order_by("part__sequence", "block__number", "number")
        .values_list(
            "pk",
            "part_id",
            "part__designator",
            "block_id",
            "block__number",
            "number",
            "part__revision",
            "revision",
            *procedure,
        )
    )
    if not include_out:
        signed = Exists(
            ReportVersion.objects.filter(report__case_id=OuterRef("part__case_id"), kind="original")
        )
        blocks = blocks.exclude(
            guards.is_out("block") | return_guards.is_returned("block") | is_gone("block")
        )
        slides = slides.exclude(
            guards.is_out("slide")
            | return_guards.is_returned("slide")
            | return_guards.is_returned("block", "block_id")
            | is_gone("slide")
            | is_gone("block", "block_id")
            | (signed & guards.is_out("block", "block_id"))
        )
    return blocks, slides


def _sources(case, *, include_out=False):
    blocks, slides = _source_rows(case.pk, include_out=include_out)
    for pk, part, letter, number, part_revision, revision, *details in blocks:
        label = block_label(case.number, letter, number)
        source = Source(f"block:{pk}", label, part, pk, None, letter, part_revision, *details)
        yield source, (pk, part_revision, revision)
    for pk, part, letter, block, block_number, number, part_revision, revision, *details in slides:
        label = slide_label(case.number, letter, block_number, number)
        source = Source(f"slide:{pk}", label, part, block, pk, letter, part_revision, *details)
        yield source, (pk, part_revision, revision)


def _revisions():
    active = offered_stains().filter(kind__in=(StainKind.ROUTINE, *RUN_KINDS))
    latest = StainRevision.objects.filter(stain_id=OuterRef("pk")).order_by("-sequence")
    offered = active.annotate(current=Subquery(latest.values("pk")[:1])).values("current")
    for row in StainRevision.objects.filter(pk__in=offered).order_by("stain__name", "pk"):
        yield Revision(row.pk, stain_as_frozen(row))


@dataclass(frozen=True)
class OrderReview:
    sources: tuple[Source, ...]
    targets: tuple[Reference, ...]
    facts: tuple


def _order_review(user, case, sources):
    """Read work and authority once, before inserting any members of a panel."""
    targets = ()
    if case.status == SIGNED_OUT:
        targets = tuple(
            Reference(pk, number)
            for pk, number in ReportVersion.objects.filter(
                report__case_id=case.pk, replaced_by=None
            )
            .order_by("-sequence")
            .values_list("pk", "number")
        )
    facts = (
        case.status,
        case.revision,
        case.case_type__revision,
        case.assignment_id,
        case.version_id,
        work_count(case.pk),
        [(row.key, revisions) for row, revisions in sources],
    )
    if case.consultation_workflow:
        from consultations.selectors import intake_evidence

        # A void restores the same choices, but a new request needs a fresh review.
        facts += (intake_evidence(user, case.pk), case.last_return)
    # A completed send-back can leave every other reviewed fact unchanged.
    # Earlier forms are still verifiable before the first handoff or after sign-out.
    if case.status != SIGNED_OUT and (count := handoffs(case.pk)):
        facts += (count,)
    return OrderReview(tuple(row for row, _ in sources), targets, facts)


def _single_choices(case, review):
    """Keep the existing single-order evidence independent of the panel catalog."""
    signed = case.status == SIGNED_OUT
    revisions = tuple(_revisions())
    replacements = tuple(
        Reference(pk, order_number(case.number, sequence))
        for pk, sequence in Order.objects.filter(
            case_id=case.pk,
            target__isnull=not signed,
            events__kind=EventKind.CANCELLED,
            replacement=None,
        )
        .order_by("-sequence")
        .values_list("pk", "sequence")
    )
    reading = evidence.digest(
        *review.facts,
        [row.pk for row in revisions],
        [row.pk for row in review.targets],
        [row.pk for row in replacements],
    )
    return revisions, replacements, reading


def _panel_review(review):
    return evidence.digest(
        *review.facts,
        [row.pk for row in review.targets],
        [
            (
                row.part_id,
                row.procedure_id,
                row.procedure_revision,
                row.procedure_code,
                row.procedure_name,
            )
            for row in review.sources
        ],
    )


def _panels(user, case_id, review):
    if not any(source.procedure_id for source in review.sources):
        return
    base = _panel_review(review)
    for panel in offered_marker_panels():
        stains = tuple(member.stain_revision for member in panel.members.all())
        reading = evidence.panel_digest(base, panel, stains)
        yield Panel(
            panel.pk,
            panel.code,
            panel.name,
            panel.sequence,
            tuple(Revision(row.pk, stain_as_frozen(row)) for row in stains),
            evidence.issue(user, "place_panel", case_id, panel.pk, reading),
        )


def orderable_case(user, case_id):
    """The case or report page has already checked the pathologist's authority."""
    blocks, slides = _source_rows(OuterRef("pk"))
    eligible = material.workflow() & (Q(Exists(blocks)) | Q(Exists(slides)))
    return (
        readable_cases(user)
        .filter(Q(case_type__kind=CaseKind.SURGICAL) | eligible, pk=case_id)
        .exists()
    )


def options(user, case_id):
    case = _review_case(user, case_id)
    if (
        case is None
        or (case.case_type__kind != CaseKind.SURGICAL and not case.consultation_workflow)
        or case.status not in (READY_FOR_REVIEW, FURTHER_WORK, SIGNED_OUT)
        or not responsible(user, signed=case.status == SIGNED_OUT, assignee=case.assignee)
    ):
        return None
    review = _order_review(user, case, tuple(_sources(case)))
    revisions, replacements, reading = _single_choices(case, review)
    return Options(
        case.pk,
        case.number,
        case.status == SIGNED_OUT,
        evidence.issue(user, "place", case.pk, None, reading),
        review.sources,
        revisions,
        review.targets,
        replacements,
        tuple(_panels(user, case.pk, review)),
    )


@dataclass(frozen=True)
class Run:
    pk: int
    stainer: str
    fluorescent: bool | None
    matched: bool


@dataclass(frozen=True)
class Entry:
    pk: int
    kind: EventKind
    actor: str
    recorded_at: datetime
    reason: str
    output: str
    stainer: str
    fluorescent: bool | None
    observation: str
    outcome: str
    control_reference: str
    reaction: str
    positive: str
    negative: str
    run_id: int | None


@dataclass(frozen=True)
class OrderedPanel:
    pk: int
    panel_revision_id: int
    code: str
    name: str
    sequence: int
    designator: str
    part_revision: int
    procedure_id: int
    procedure_code: str
    procedure_name: str
    procedure_revision: int
    orders: tuple[Reference, ...]


def _ordered_panels(case, orders):
    """One projection per batch, including sibling links when opening a single order."""
    ids = {row.panel_order_id for row in orders if row.panel_order_id}
    if not ids:
        return {}
    siblings = (
        Order.objects.filter(case_id=case.pk)
        .only("panel_order_id", "sequence")
        .order_by("panel_position")
    )
    batches = (
        PanelOrder.objects.filter(pk__in=ids, part__case_id=case.pk)
        .select_related("part", "panel_revision")
        .only(
            "part__designator",
            "part_revision",
            "procedure_id",
            "procedure_code",
            "procedure_name",
            "procedure_revision",
            "panel_revision__code",
            "panel_revision__name",
            "panel_revision__sequence",
        )
        .prefetch_related(Prefetch("orders", queryset=siblings, to_attr="siblings"))
    )
    return {
        batch.pk: OrderedPanel(
            batch.pk,
            batch.panel_revision_id,
            batch.panel_revision.code,
            batch.panel_revision.name,
            batch.panel_revision.sequence,
            batch.part.designator,
            batch.part_revision,
            batch.procedure_id,
            batch.procedure_code,
            batch.procedure_name,
            batch.procedure_revision,
            tuple(
                Reference(row.pk, order_number(case.number, row.sequence)) for row in batch.siblings
            ),
        )
        for batch in batches
    }


@dataclass(frozen=True)
class Detail:
    pk: int
    number: str
    case_id: int
    case_number: str
    signed: bool
    kind: Kind
    source: str
    ordered_at: datetime
    ordered_by: str
    reason: str
    stain: FrozenStain | None
    status: str
    outstanding: bool
    output: str
    next_output: str
    slide_id: int | None
    can_recut: bool
    target_id: int | None
    target_number: str
    completion_id: int | None
    issued_id: int | None
    issued_number: str
    replaces_id: int | None
    replaces_number: str
    replacement_id: int | None
    replacement_number: str
    events: tuple[Entry, ...]
    tokens: dict[str, str]
    run: Run | None
    blocked: str
    rejection_id: int | None
    cancellation_id: int | None
    panel: OrderedPanel | None
    panel_position: int | None


def _label(order, slide):
    return slide_label(
        order.case.number,
        order.part.designator,
        slide.block.number if slide.block_id else None,
        slide.number,
    )


def _entry(order, number, event):
    identifier = ""
    if event.slide_id:
        identifier = _label(order, event.slide)
    elif event.output_number:
        identifier = f"{number}-{event.output_number}"
    return Entry(
        event.pk,
        EventKind(event.kind),
        name_of(event.actor),
        event.recorded_at,
        event.reason,
        identifier,
        event.stainer,
        event.fluorescent,
        event.get_observation_display(),
        event.get_outcome_display(),
        event.control_reference,
        event.get_reaction_display(),
        event.get_positive_display(),
        event.get_negative_display(),
        event.run_id,
    )


@dataclass(frozen=True)
class Progress:
    """One output and its own run history, up to and including an unfinished repeat."""

    output: Event | None
    run: Run | None
    stained: bool
    outcome: str


def progress(events):
    output = run = None
    stained = False
    outcome = ""
    for event in events:
        if event.kind == EventKind.OUTPUT:
            output = event
            run, stained, outcome = None, False, ""
        elif event.kind == EventKind.STAINED:
            stained = True
        elif event.kind == EventKind.STARTED:
            run = Run(event.pk, event.stainer, event.fluorescent, False)
        elif event.observation == Observation.MATCHED:
            run = Run(run.pk, run.stainer, run.fluorescent, True)
        elif event.kind == EventKind.ABANDONED:
            run = None
        elif event.kind == EventKind.ENDED:
            run, outcome = None, event.outcome
    return Progress(output, run, stained, outcome)


def _steps(order, state, stain, latest):
    """Status, any block, and actions allowed for the responsible person and the bench."""
    if order.slide_id and order.slide.is_rejected:
        return "Source rejected", "Cancel this order. The source slide was rejected.", ["cancel"]
    if state.output is None or latest == EventKind.INVALIDATED:
        return "Waiting for output", "", ["cancel", "produce"]
    if not order.target_id:
        slide = state.output.slide
        if slide.is_rejected:
            if slide.to_cut_again:
                return "Waiting for a recut", "Use Cut again for the rejected output.", ["cancel"]
            return "Output rejected", "Cancel this order and reorder if needed.", ["cancel"]
        if slide.stained_at is None:
            return "Waiting for staining", "", ["cancel"]
        return "Waiting for checking", "", ["cancel"]
    if state.run:
        actions = ["scan", "abandon"]
        if state.run.matched:
            actions.append("end")
        return "Stain run open", "End or abandon the open run first.", actions
    actions = ["cancel"]
    if not stain:
        return "Waiting for output", "", actions
    if stain.needs_control or stain.kind in RUN_KINDS:
        actions.append("start")
    if not state.stained:
        actions.append("stain")
    if stain.needs_control and state.outcome != Outcome.ACCEPTABLE:
        if state.outcome:
            return "Repeat needed", "Repeat the run with an acceptable control.", actions
        return (
            "Control required",
            "Record a run with an acceptable control before checking.",
            actions,
        )
    if state.stained:
        return "Waiting for checking", "", [*actions, "check"]
    return "Waiting for staining", "", actions


def _next(order, number, output, next_number):
    if order.target_id:
        return f"{number}-{output.output_number + 1 if output else 1}"
    block = order.block if order.block_id else order.slide.block
    return slide_label(
        order.case.number, order.part.designator, block.number if block else None, next_number
    )


@dataclass(frozen=True)
class Reading:
    order: Order
    detail: Detail
    digest: str
    progress: Progress
    first: int


def _detail(user, case, order, *, checker, owner, issues, next_numbers, cancellation, panel):
    number = order_number(case.number, order.sequence)
    signed = order.target_id is not None
    target = issues.get(order.target_id)
    stain = stain_as_frozen(order.stain_revision) if order.stain_revision_id else None
    source = (
        block_label(case.number, order.part.designator, order.block.number)
        if order.block_id
        else _label(order, order.slide)
    )
    events = order.steps
    head = events[-1] if events else None
    latest = head.kind if head else None
    state = progress(events)
    output = state.output
    slide = output and output.slide
    identifier = _entry(order, number, output).output if output else ""
    rejection = getattr(order.part, "rejection", None)
    completion = issued = None
    actions, blocked, waiting = [], "", False
    if latest == EventKind.CANCELLED:
        status = "Cancelled"
    elif case.status == CANCELLED:
        status = "Case cancelled"
    elif rejection:
        status = "Part rejected"
    elif latest == EventKind.COMPLETED:
        status = "Completed"
        if signed:
            issued = next((v for v in issues.values() if v.further_completion_id == head.pk), None)
            if issued:
                status = "Reported"
            else:
                completion = head.pk
                status = "Awaiting addendum"
                if order.source_returned:
                    blocked = (
                        "You cannot reopen this order. Its source material was returned "
                        "to the referring laboratory."
                    )
                elif order.source_disposed:
                    blocked = "You cannot reopen this order. Its source material was disposed of."
                elif order.source_lent:
                    blocked = LENT.format("reopening this order")
                elif order.source_out or order.parent_out:
                    blocked = guards.RETURN_FIRST
                else:
                    actions = ["invalidate"]
    else:
        status, blocked, actions = _steps(order, state, stain, latest)
        if "produce" in actions and (order.source_disposed or order.source_lent):
            blocked = (
                "The source material was disposed of. Cancel this order."
                if order.source_disposed
                else LENT.format("recording an output")
            )
            actions = ["cancel"]
        elif order.parent_out and (
            "produce" in actions or (not signed and slide and slide.to_cut_again)
        ):
            blocked = "The source block is out on a send-out. Record its return before cutting."
            actions = ["cancel"]
        elif (
            not signed and order.parent_out and slide and slide.stained_at and not slide.is_rejected
        ):
            blocked = "Record the return of the source block before checking its slide."
        waiting = True
    block_id = order.block_id or order.slide.block_id
    first = next_numbers.get((order.part_id, block_id), 0) + 1
    proposed = _next(order, number, output, first) if "produce" in actions else ""
    reading = evidence.digest(
        case.status,
        case.revision,
        case.assignment_id,
        case.version_id,
        order.part.revision,
        order.checksum,
        head and head.pk,
        proposed,
        slide and slide.revision,
        order.slide_id and order.slide.revision,
        issued and issued.pk,
    )
    if case.last_return and "invalidate" in actions:
        reading = evidence.digest(reading, case.last_return)
    tokens = {
        action: evidence.issue(user, action, case.pk, order.pk, reading)
        for action in actions
        if (owner if action in ("cancel", "invalidate") else checker)
    }
    replacement = getattr(order, "replacement", None)
    detail = Detail(
        order.pk,
        number,
        case.pk,
        case.number,
        signed,
        Kind(order.kind),
        source,
        order.ordered_at,
        name_of(order.ordered_by),
        order.reason,
        stain,
        status,
        waiting,
        identifier,
        proposed,
        slide and slide.pk,
        status == "Waiting for a recut" and not order.parent_out,
        order.target_id,
        target.number if target else "",
        completion,
        issued and issued.pk,
        issued.number if issued else "",
        order.replaces_id,
        order_number(case.number, order.replaces.sequence) if order.replaces_id else "",
        replacement and replacement.pk,
        order_number(case.number, replacement.sequence) if replacement else "",
        tuple(_entry(order, number, step) for step in events),
        tokens,
        state.run,
        blocked,
        rejection and rejection.decision_id,
        cancellation,
        panel,
        order.panel_position,
    )
    return Reading(order, detail, reading, state, first)


def _source(condition):
    """`condition` on the block or slide an order names, or the block that slide was cut from."""
    return (
        condition("block", "block_id")
        | condition("slide", "slide_id")
        | condition("block", "slide__block_id")
    )


def _readings(user, case, order_id=None):
    steps = (
        Event.objects.select_related("actor", "slide__block")
        .only(
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "slide__number",
            "slide__block__number",
            "slide__revision",
            "slide__stained_at",
            "slide__rejected_at",
            "slide__to_cut_again",
            "order_id",
            "sequence",
            "kind",
            "recorded_at",
            "reason",
            "output_number",
            "run_id",
            "stainer",
            "fluorescent",
            "observation",
            "outcome",
            "control_reference",
            "reaction",
            "positive",
            "negative",
        )
        .order_by("sequence")
    )
    orders = Order.objects.filter(case_id=case.pk).annotate(
        source_returned=links.source_returned(),
        source_out=guards.is_out("block", "block_id") | guards.is_out("slide", "slide_id"),
        parent_out=guards.is_out("block", "slide__block_id"),
        source_lent=_source(is_on_loan),
        source_disposed=_source(is_disposed),
    )
    if order_id is not None:
        orders = orders.filter(pk=order_id)
    orders = list(
        orders.select_related(
            "case",
            "part__rejection",
            "slide__block",
            "block",
            "replaces",
            "replacement",
            "stain_revision",
            "ordered_by",
        )
        .only(
            "case__number",
            "part__designator",
            "part__revision",
            "part__rejection__decision_id",
            "slide__number",
            "slide__block__number",
            "slide__rejected_at",
            "slide__revision",
            "slide__kind",
            "block__number",
            "replaces__sequence",
            "replacement__sequence",
            "stain_revision__data",
            "stain_revision__sequence",
            "ordered_by__first_name",
            "ordered_by__last_name",
            "ordered_by__username",
            "kind",
            "sequence",
            "target_id",
            "ordered_at",
            "reason",
            "checksum",
            "panel_order_id",
            "panel_position",
        )
        .prefetch_related(Prefetch("events", queryset=steps, to_attr="steps"))
        .order_by("-sequence")
    )
    if not orders:
        return
    panels = _ordered_panels(case, orders)
    issues = {}
    if case.version_id:
        issues = {
            v.pk: v
            for v in ReportVersion.objects.filter(report__case_id=case.pk).values_list(
                "pk", "number", "further_completion_id", named=True
            )
        }
    next_numbers = {
        (pk, block): highest
        for pk, block, highest in Slide.objects.filter(part__case_id=case.pk)
        .values("part_id", "block_id")
        .annotate(highest=Max("number"))
        .values_list("part_id", "block_id", "highest")
    }
    cancellation = None
    if case.status == CANCELLED:
        cancellation = CaseCorrection.objects.get(case_id=case.pk, kind=CorrectionKind.CANCEL).pk
    owner = responsible(user, signed=case.status == SIGNED_OUT, assignee=case.assignee)
    checker = can_check(user)
    for order in orders:
        yield _detail(
            user,
            case,
            order,
            owner=owner,
            checker=checker,
            issues=issues,
            next_numbers=next_numbers,
            cancellation=cancellation,
            panel=panels.get(order.panel_order_id),
        )


def detail(user, case_id, order_id):
    case = _review_case(user, case_id, records=True)
    if case is None or not valid_id(order_id):
        return None
    found = next(_readings(user, case, order_id), None)
    return found.detail if found else None


def history(user, case_id):
    case = _review_case(user, case_id, records=True)
    if case is None:
        return ()
    return tuple(row.detail for row in _readings(user, case))
