"""Marker drafts on scoped cases. Use the page's one_reading and reading_account.

Ordinary and ordered slides share one display. Results on signed-case work
belong only to the editor of that exact unissued completion. No report body
or patient details are read here.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.db.models import F, OuterRef, Subquery
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.roles import effective_roles
from cases.models import Case
from cases.selectors import case_records, readable_cases
from cases.status import with_status
from catalog.models import MARKER_KINDS
from catalog.revisions import FrozenStain, checksum
from catalog.selectors import offered_marker_choices, stain_as_frozen
from core import access
from core.models import AccessKind
from core.signoffs import name_of
from custody.material import valid_id
from further_work import links
from further_work.models import Event, EventKind, Order, order_number
from histology.checking import handoffs, histology_work
from histology.models import Slide, slide_label
from reports.stage import SIGNED_OUT
from requisitions.status import issue_sequence

from .diagnosis import patient_context
from .marker_projection import choice_data, slide_state
from .models import Assignment, MarkerResultRevision
from .permissions import can_read_drafts, can_take
from .selectors import review_stages

_EXCLUDED = {
    "case": "Case cancelled.",
    "part": "Part rejected.",
    "rejected": "Slide rejected.",
    "withdrawn": "Block withdrawn.",
    "unchecked": "Slide not checked.",
    "cancelled": "Order cancelled.",
    "completion": "The order has no current completion for this slide.",
    "source": "Source slide rejected.",
    "": "",
}


@dataclass(frozen=True)
class Entry:
    pk: int
    number: int
    choice_revision_id: int | None
    choice: dict | None
    narrative: str
    intensity: str
    intensity_unit: str
    proportion: str
    proportion_unit: str
    withdrawn: bool
    reason: str
    recorder: str
    recorded_at: datetime


@dataclass(frozen=True)
class Output:
    part_id: int
    part: str
    slide_id: int | None
    completion_id: int | None
    output: str
    stain: FrozenStain
    history: tuple[Entry, ...]
    excluded: str
    may_edit: bool

    @property
    def current(self):
        if self.history and not self.excluded and not self.history[0].withdrawn:
            return self.history[0]
        return None


@dataclass(frozen=True)
class Choice:
    pk: int
    code: str
    name: str
    sequence: int


@dataclass(frozen=True)
class Editor:
    case_id: int
    case_number: str
    row: Output
    token: str
    choices: tuple[Choice, ...]
    target_id: int | None
    target_number: str


def note(request, user, case_id):
    patient_id = case_records(user).values_list("patient_id", flat=True).get(pk=case_id)
    access.note(request, AccessKind.HISTORY, target=Case(pk=case_id), patient_id=patient_id)


def _case(user, case_id, *, records=False):
    scoped = case_records(user) if records else readable_cases(user)
    if not valid_id(case_id) or not can_read_drafts(effective_roles(user)):
        return None
    latest = Assignment.objects.filter(case_id=OuterRef("pk")).order_by("-sequence")
    return (
        with_status(scoped.filter(pk=case_id))
        .annotate(
            assignment_id=Subquery(latest.values("pk")[:1]),
            assignee=Subquery(latest.values("pathologist_id")[:1]),
        )
        .values_list(
            "pk",
            "number",
            "status",
            "revision",
            "patient_id",
            "assignment_id",
            "assignee",
            named=True,
        )
        .first()
    )


def _may_draft(user, case):
    return case.status in review_stages() and case.assignee == user.pk and can_take(user)


@sensitive_variables()
def _history(case_id, **where):
    history = defaultdict(list)
    revisions = (
        MarkerResultRevision.objects.filter(case_id=case_id, **where)
        .select_related("choice_revision")
        .order_by("-case_sequence")
    )
    for row in revisions:
        history[row.slide_id, row.completion_id].append(
            Entry(
                row.pk,
                row.number,
                row.choice_revision_id,
                choice_data(row.choice_revision),
                row.narrative,
                row.intensity,
                row.intensity_unit,
                row.proportion,
                row.proportion_unit,
                row.withdrawn,
                row.reason,
                row.recorder,
                row.recorded_at,
            )
        )
    return history


def _slides(case_id):
    completion = Event.objects.filter(slide_id=OuterRef("pk"), kind=EventKind.COMPLETED)
    return (
        Slide.objects.filter(
            part__case_id=case_id,
            checked_at__isnull=False,
            stain_revision__data__stain__kind__in=MARKER_KINDS,
        )
        .select_related("stain_revision")
        .annotate(
            letter=F("part__designator"),
            part_sequence=F("part__sequence"),
            part_revision=F("part__revision"),
            block_number=F("block__number"),
            completion_id=Subquery(completion.values("pk")[:1]),
            state=slide_state("pk"),
        )
    )


def _ordinary(case, slide, history, may_edit):
    revision = slide.stain_revision
    excluded = _EXCLUDED[slide.state]
    if checksum(revision.data) != revision.data_sha256:
        excluded = "The marker revision could not be verified."
    return Output(
        slide.part_id,
        slide.letter,
        slide.pk,
        slide.completion_id,
        slide_label(case.number, slide.letter, slide.block_number, slide.number),
        stain_as_frozen(revision),
        tuple(history[slide.pk, slide.completion_id]),
        excluded,
        may_edit and not excluded,
    )


@sensitive_variables()
def outputs(user, case_id):
    """All checked ordinary marker slides, with excluded results kept in history."""
    case = _case(user, case_id, records=True)
    if case is None:
        return ()
    return _ordinary_outputs(case, may_edit=_may_draft(user, case))


@sensitive_variables()
def review_outputs(case, *, roles, may_edit=False):
    """Use the scoped CaseFacts, roles and assignment decision from the same one_reading."""
    if not can_read_drafts(roles):
        return ()
    return _ordinary_outputs(case, may_edit=may_edit)


@sensitive_variables()
def _ordinary_outputs(case, *, may_edit):
    slides = list(_slides(case.pk))
    if not slides:
        return ()
    history = _history(case.pk, slide__isnull=False)
    rows = [(slide.part_sequence, _ordinary(case, slide, history, may_edit)) for slide in slides]
    rows.sort(key=lambda pair: (pair[0], pair[1].output))
    return tuple(row for _, row in rows)


def _signed_order(case, order_id):
    order = (
        Order.objects.filter(
            pk=order_id, case_id=case.pk, kind__in=MARKER_KINDS, target__isnull=False
        )
        .exclude(events__issued_version__isnull=False)
        .select_related("stain_revision")
        .annotate(letter=F("part__designator"), part_revision=F("part__revision"))
        .first()
    )
    if order and (
        order.checksum == order.stain_revision.data_sha256 == checksum(order.stain_revision.data)
    ):
        return order
    return None


def _signed_row(order, completion_id, output, history, excluded=""):
    return Output(
        order.part_id,
        order.letter,
        None,
        completion_id,
        output,
        stain_as_frozen(order.stain_revision),
        tuple(history[None, completion_id]),
        excluded,
        not excluded,
    )


@sensitive_variables()
def excluded_completions(user, case_id, order_id):
    """Invalidated marker drafts on one unreported order. Never read an issued result."""
    from reports.services import can_add_addendum

    if not valid_id(order_id) or not can_add_addendum(user):
        return ()
    case = _case(user, case_id)
    if case is None or case.status != SIGNED_OUT:
        return ()
    order = _signed_order(case, order_id)
    if order is None:
        return ()
    invalidation = order.events.filter(
        kind=EventKind.INVALIDATED, output_number=OuterRef("output_number")
    )
    excluded = list(
        order.events.filter(kind=EventKind.COMPLETED)
        .annotate(why=Subquery(invalidation.values("reason")[:1]))
        .filter(why__isnull=False)
        .order_by("-sequence")
        .values_list("pk", "output_number", "why")
    )
    history = _history(case.pk, slide=None, completion_id__in=[pk for pk, _, _ in excluded])
    number = order_number(case.number, order.sequence)
    return tuple(
        _signed_row(order, pk, f"{number}-{output}", history, f"Completion withdrawn. {why}")
        for pk, output, why in excluded
        if (None, pk) in history
    )


def _valid_request(slide_id, completion_id):
    if slide_id is not None:
        return valid_id(slide_id) and completion_id is None
    return valid_id(completion_id)


@sensitive_variables()
def _review(user, case_id, slide_id, completion_id, *, locked_work=None):
    """The reading repeated under the writer's material locks. Keep identity keys private."""
    if not _valid_request(slide_id, completion_id):
        return None
    case = _case(user, case_id)
    if case is None:
        return None
    target_id, target_number = None, ""
    if slide_id is not None:
        if not _may_draft(user, case):
            return None
        source = _slides(case.pk).filter(pk=slide_id).first()
        if source is None or source.state:
            return None
        row = _ordinary(case, source, _history(case.pk, slide_id=slide_id), True)
        if not row.may_edit:
            return None
    else:
        from reports.services import can_add_addendum

        if case.status != SIGNED_OUT or not can_add_addendum(user):
            return None
        # Writers already hold this completion's order before the report row.
        completion = links.for_addendum(user, case.pk, completion_id)
        if completion is None:
            return None
        source = _signed_order(case, completion.order_id)
        if source is None:
            return None
        history = _history(case.pk, slide=None, completion_id=completion.pk)
        row = _signed_row(source, completion.pk, completion.output, history)
        target_id, target_number = completion.current_target_id, completion.current_target_number
    choices = tuple(
        Choice(*values)
        for values in offered_marker_choices(
            row.current.choice_revision_id if row.current else None
        ).values_list("pk", "code", "name", "sequence")
    )
    facts = (
        user.pk,
        name_of(user),
        case.pk,
        case.revision,
        case.status,
        patient_context(user.pk, case.pk, None),
        case.assignment_id if slide_id else None,
        target_id,
        row.part_id,
        source.part_revision,
        row.slide_id,
        row.completion_id,
        source.stain_revision_id,
        row.history[0].pk if row.history else None,
        handoffs(case.pk),
        histology_work(case.pk) if locked_work is None else locked_work,
        issue_sequence(case.pk),
        tuple(choice.pk for choice in choices),
    )
    token = salted_hmac("signout.marker.review", repr(facts), algorithm="sha256").hexdigest()
    return Editor(case.pk, case.number, row, token, choices, target_id, target_number), case, source


@sensitive_variables()
def editor(user, case_id, *, slide_id=None, completion_id=None):
    review = _review(user, case_id, slide_id, completion_id)
    return review[0] if review else None
