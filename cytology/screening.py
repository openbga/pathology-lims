"""Screen one preparation at a time and retain every reviewed roster.

The case page owns the access record. Its projections are built in one reading
and its opaque action evidence is rebuilt under the same locks as other case
work. Notes and reasons belong only to this authorized, attributed history.
"""

import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import NamedTuple
from unicodedata import normalize

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User
from cases import stages
from cases.models import Case
from cases.selectors import case_records
from cases.services import lock_case_parts
from cases.status import closed
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.signoffs import name_of
from custody.material import valid_id
from histology.checking import handoffs
from histology.models import Block, Slide, SlideKind, block_code, slide_code
from referrals.guards import RETURN_FIRST, outstanding, require_internal
from referrals.models import DispatchLine
from requisitions.status import issue_sequence, require_material
from signout.models import Assignment
from stations.models import Kind

from .models import Screening
from .parts import hold_patient_key
from .permissions import can_screen, require_reviewer, require_screener
from .screen_models import NOTES_MAX, REASON_MAX, ScreeningAction
from .workflow import require_workflow
from .workload import hold_workload, workload_error

STALE = "The case or screening changed. Reopen the case and review the preparation again."
EVENTS = {
    ScreeningAction.SCREEN: "cytology.screened",
    ScreeningAction.CORRECT: "cytology.screening_corrected",
    ScreeningAction.VOID: "cytology.screening_voided",
}


@dataclass(frozen=True)
class CoveredSlide:
    slide_id: int
    code: str
    revision: int
    kind: str
    kind_label: str
    stain_revision_id: int


@dataclass(frozen=True)
class ScreeningRow:
    pk: int
    number: int
    action: str
    action_label: str
    recorded_by_id: int
    recorder: str
    recorded_at: datetime
    notes: str
    reason: str
    part_record_id: int
    part_revision: int
    case_revision: int
    slides: tuple[CoveredSlide, ...]

    @property
    def slide_count(self):
        return len(self.slides)


@dataclass(frozen=True)
class Preparation:
    part_id: int
    designator: str
    slide_id: int | None
    block_id: int | None
    code: str
    kind: str
    kind_label: str
    content_note: str
    active: bool
    changed: bool
    reasons: tuple[str, ...]
    status: str
    slides: tuple[CoveredSlide, ...]
    history: tuple[ScreeningRow, ...]
    current: ScreeningRow | None
    evidence: str
    correction_evidence: str
    void_evidence: str

    @property
    def head(self):
        return self.history[0] if self.history else None

    @property
    def pending(self):
        return self.active and self.current is None

    @property
    def blocked(self):
        return bool(self.reasons)

    @property
    def slide_count(self):
        return len(self.slides)


class _State(NamedTuple):
    """The eligibility facts also used by the database and the case predicates."""

    part_id: int
    slide_id: int | None
    block_id: int | None
    preparation_revision: int
    part_revision: int
    move_sequence: int
    part_record_id: int | None
    part_rejected: bool
    active: bool
    has_source: bool
    has_adequacy: bool
    unchecked: bool
    replacement_due: bool
    checked: list | None
    head_id: int | None
    covered: bool


def _states(case_id):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT part_id, slide_id, block_id, preparation_revision, part_revision,
                   move_sequence, part_record_id, part_rejected, active, has_source, has_adequacy,
                   unchecked, replacement_due, checked, head_id, covered
            FROM cytology_screen_preparations(%s)
            """,
            [case_id],
        )
        return [_State(*row) for row in cursor]


def _case(actor, case_id):
    if not valid_id(case_id):
        raise Case.DoesNotExist
    return (
        case_records(actor)
        .annotate(is_closed=closed())
        .values_list("pk", "revision", "patient_id", "is_closed", named=True)
        .get(pk=case_id)
    )


def _context(actor, case):
    # Even a send followed by a return, or a new slide since rejected,
    # requires a fresh reading. Neither record can disappear.
    return (
        actor.pk,
        name_of(actor),
        case,
        issue_sequence(case.pk),
        handoffs(case.pk),
        Assignment.objects.filter(case_id=case.pk).count(),
        DispatchLine.objects.filter(dispatch__case_id=case.pk).count(),
        Slide.objects.filter(part__case_id=case.pk).count(),
    )


def _token(context, item, action):
    payload = json.dumps((context, item, action))
    return salted_hmac("cytology.screening", payload, algorithm="sha256").hexdigest()


def _reasons(item, is_closed, away):
    if item.part_rejected:
        return ("The part was rejected.",)
    reasons = []
    if not item.active:
        reasons.append("The block was withdrawn." if item.block_id else "The slide was rejected.")
    elif is_closed:
        return ("The case is closed.",)
    else:
        if not item.has_source:
            reasons.append("Correct the part source on the case first.")
        if not item.has_adequacy:
            reasons.append("Record the part's adequacy first.")
        if item.unchecked:
            reasons.append("Slide checks are still outstanding.")
        elif not item.checked:
            reasons.append("The block has no checked slide for review.")
        if away:
            reasons.append(RETURN_FIRST)
    if item.replacement_due:
        reasons.append("A replacement slide is still due.")
    return tuple(reasons)


def _allowed(item, actor, head):
    if not item.covered or head.recorded_by_id != actor.pk:
        # Another screener records their own work with a reason. They never
        # correct a colleague's notes or silently take over attribution.
        return (ScreeningAction.SCREEN,)
    return (ScreeningAction.CORRECT, ScreeningAction.VOID)


@sensitive_variables()
def _history(case_id, slides):
    grouped = defaultdict(list)
    records = (
        Screening.objects.filter(case_id=case_id).prefetch_related("slides").order_by("-number")
    )
    for record in records:
        covered = tuple(
            replace(slides[link.slide_id], revision=link.revision)
            for link in sorted(record.slides.all(), key=lambda link: link.slide_id)
        )
        grouped[record.slide_id, record.block_id].append(
            ScreeningRow(
                record.pk,
                record.number,
                record.action,
                record.get_action_display(),
                record.recorded_by_id,
                record.recorder,
                record.recorded_at,
                record.notes,
                record.reason,
                record.part_record_id,
                record.part_revision,
                record.case_revision,
                covered,
            )
        )
    return grouped


def _status(item, head):
    if item.part_rejected:
        return "Part rejected"
    if not item.active:
        return "Block withdrawn" if item.block_id else "Slide rejected"
    if item.covered:
        return "Screened"
    if not head:
        return "Screening pending"
    if head.action == ScreeningAction.VOID:
        return "Screening voided"
    return "Screening out of date"


@sensitive_variables()
def preparations(user, case_id):
    """Current and excluded material, including history on closed cases."""
    with one_reading():
        if not valid_id(getattr(user, "pk", None)):
            raise PermissionDenied
        actor = (
            User.objects.only("is_active", "client_id", "username", "first_name", "last_name")
            .filter(pk=user.pk)
            .first()
        )
        if actor is None:
            raise PermissionDenied
        require_reviewer(actor)
        case = _case(actor, case_id)
        states = _states(case.pk)
        if not states:
            return ()
        return _rows(actor, case, states)


@sensitive_variables()
def _rows(actor, case, states):
    out = set(outstanding().filter(dispatch__case_id=case.pk).values_list("kind", "item_id"))
    away = {(None, pk) for kind, pk in out if kind == Kind.BLOCK}
    slides = {}
    items = {}
    for slide in Slide.objects.filter(part__case_id=case.pk).values_list(
        "pk",
        "revision",
        "number",
        "part__sequence",
        "part__designator",
        "block_id",
        "block__number",
        "kind",
        "stain_revision_id",
        "rejected_at",
        named=True,
    ):
        # A slide can be out before it is checked. Show both blockers, but
        # never wait on a set-aside slide that does not contribute to review.
        if (
            (Kind.SLIDE, slide.pk) in out
            and slide.rejected_at is None
            and slide.kind != SlideKind.UNSTAINED
        ):
            away.add((None, slide.block_id) if slide.block_id else (slide.pk, None))
        code = slide_code(slide.part__designator, slide.block__number, slide.number)
        label = SlideKind(slide.kind).label
        slides[slide.pk] = CoveredSlide(
            slide.pk, code, slide.revision, slide.kind, label, slide.stain_revision_id
        )
        if slide.block_id is None:
            items[slide.pk, None] = (
                (slide.part__sequence, 0, slide.number),
                slide.part__designator,
                code,
                slide.kind,
                label,
                "",
            )
    for pk, seq, letter, number, note in Block.objects.filter(part__case_id=case.pk).values_list(
        "pk", "part__sequence", "part__designator", "number", "content_note"
    ):
        items[None, pk] = (
            (seq, 1, number),
            letter,
            block_code(letter, number),
            "cell_block",
            "Cell block",
            note,
        )
    history = _history(case.pk, slides)
    context = _context(actor, case) if can_screen(actor) and not case.is_closed else None
    result = []
    for item in sorted(states, key=lambda s: items[s.slide_id, s.block_id][0]):
        key = item.slide_id, item.block_id
        _, letter, code, kind, label, note = items[key]
        past = tuple(history[key])
        head = past[0] if past else None
        reasons = _reasons(item, case.is_closed, key in away)
        evidence = {}
        if context and not reasons:
            evidence = {
                action: _token(context, item, action) for action in _allowed(item, actor, head)
            }
        result.append(
            Preparation(
                part_id=item.part_id,
                designator=letter,
                slide_id=item.slide_id,
                block_id=item.block_id,
                code=code,
                kind=kind,
                kind_label=label,
                content_note=note,
                active=item.active,
                changed=bool(item.active and not item.covered and head and head.action != "void"),
                reasons=reasons,
                status=_status(item, head),
                slides=tuple(slides[pk] for pk, _ in item.checked or ()) if item.active else (),
                history=past,
                current=head if item.covered else None,
                evidence=evidence.get("screen", ""),
                correction_evidence=evidence.get("correct", ""),
                void_evidence=evidence.get("void", ""),
            )
        )
    return tuple(result)


@sensitive_variables()
def _text(field, value, limit):
    if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
        raise ValidationError({field: "Give this as text."})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(value) > limit:
        raise ValidationError({field: f"Keep this to {limit} characters."})
    if value and not normalize("NFKC", value).strip():
        raise ValidationError({field: "Give this as text."})
    return value


def _locked(actor, case_id, slide_id, block_id):
    patient_id = hold_patient_key(actor, case_id)
    lock_case_parts(actor=actor, case_id=case_id)
    require_workflow(case_id)
    case = _case(actor, case_id)
    if case.patient_id != patient_id:
        raise ValidationError(STALE, code="stale")
    slides = Slide.objects.filter(part__case_id=case_id)
    if block_id:
        list(
            Block.objects.filter(part__case_id=case_id, pk=block_id)
            .select_for_update(of=("self",))
            .values_list("pk", flat=True)
        )
        slides = slides.filter(block_id=block_id)
    else:
        slides = slides.filter(pk=slide_id, block=None)
    list(slides.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
    require_screener(actor)
    for item in _states(case.pk):
        if (item.slide_id, item.block_id) == (slide_id, block_id):
            return case, item
    raise ValidationError(STALE, code="stale")


@sensitive_variables()
@transaction.atomic
@stages.follow
def record_screening(
    *, actor, case_id, evidence, slide_id=None, block_id=None, action="screen", notes="", reason=""
):
    """Append an examination, a notes correction by its author, or an attributed void."""
    if not at_read_committed():
        raise ValidationError("Screenings are recorded only at READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_screener(current)
    if not valid_id(case_id) or not (
        (valid_id(slide_id) and block_id is None) or (valid_id(block_id) and slide_id is None)
    ):
        raise ValidationError("Choose one preparation on this case.")
    if action not in ScreeningAction.values:
        raise ValidationError("Choose a screening action.")
    if action == ScreeningAction.SCREEN:
        hold_workload(current.pk)
    case, item = _locked(current, case_id, slide_id, block_id)
    expected = _token(_context(current, case), item, action)
    if (
        not isinstance(evidence, str)
        or len(evidence) != 64
        or not evidence.isascii()
        or not constant_time_compare(expected, evidence)
    ):
        raise ValidationError(STALE, code="stale")
    require_material(case.pk, [item.part_id])
    require_internal(
        blocks=[block_id] if block_id else (), slides=[pk for pk, _ in item.checked or ()]
    )
    prior = Screening.objects.get(pk=item.head_id) if item.head_id else None
    if _reasons(item, case.is_closed, False) or action not in _allowed(item, current, prior):
        raise ValidationError(STALE, code="stale")
    notes = _text("notes", notes, NOTES_MAX)
    reason = _text("reason", reason, REASON_MAX)
    if prior and not reason:
        raise ValidationError({"reason": "Give a reason for the new entry."})
    if not prior and reason:
        raise ValidationError({"reason": "A first screening has no reason for a change."})
    if action == ScreeningAction.CORRECT and notes == prior.notes:
        raise ValidationError({"notes": "Change the notes before saving a correction."})
    if action == ScreeningAction.VOID and notes:
        raise ValidationError({"notes": "Give only a reason for voiding a screening."})

    try:
        return _append(current, case, item, prior, action, notes, reason)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        workload_error(constraint)
        if constraint == "cytology_screen_time":
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        if constraint == "cytology_screen_valid":
            raise ValidationError(STALE, code="stale") from None
        raise


@sensitive_variables()
def _append(current, case, item, prior, action, notes, reason):
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_screen_audited DEFERRED")
    record = Screening.objects.create(
        case_id=case.pk,
        case_revision=case.revision,
        patient_id=case.patient_id,
        move_sequence=item.move_sequence,
        part_id=item.part_id,
        part_revision=item.part_revision,
        part_record_id=item.part_record_id,
        slide_id=item.slide_id,
        block_id=item.block_id,
        preparation_revision=item.preparation_revision,
        number=prior.number + 1 if prior else 1,
        previous=prior,
        action=action,
        notes=notes,
        reason=reason,
        recorded_by=current,
        recorder=name_of(current),
    )
    record_event(
        actor=current,
        action=EVENTS[action],
        obj=record,
        after={
            "case": case.pk,
            "part": item.part_id,
            "part_record": item.part_record_id,
            "slide": item.slide_id,
            "block": item.block_id,
            "number": record.number,
            "previous": record.previous_id,
        },
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_screen_audited IMMEDIATE")
        cursor.execute("SET CONSTRAINTS cytology_screen_audited DEFERRED")
    return record
