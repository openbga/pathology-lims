"""Case-wide gynecologic screening. Signing is a separate, explicit action.

The case page records the read. History rows contain only the facts the reviewer
can see. Worklists and release use the same eligibility decision as the page.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import (
    BigIntegerField,
    BooleanField,
    Exists,
    Func,
    OuterRef,
    Q,
    Subquery,
    Value,
)
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User
from cases.services import lock_case_parts
from catalog.gynecology import hold_choices
from catalog.models import GynecologyChoiceRevision, GynecologyKind
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.signoffs import name_of
from custody.material import valid_id
from histology.models import Slide, slide_code
from referrals.guards import RETURN_FIRST
from requisitions.status import issue_sequence
from signout.models import Assignment

from . import gynecology
from .gynecology_models import REASON_MAX
from .models import GynecologyScreen, GynecologyScreenSlide, GynecologyWorkflow, PrimaryAction
from .parts import hold_patient_key
from .permissions import can_screen, require_reviewer, require_screener
from .screening import _text
from .workload import hold_workload, workload_error

EVENTS = {
    PrimaryAction.SCREEN: "cytology.primary_screened",
    PrimaryAction.CORRECT: "cytology.primary_corrected",
    PrimaryAction.VOID: "cytology.primary_voided",
}
BLOCKERS = {
    "closed": "The case is closed.",
    "held": "Resolve the requisition hold before screening.",
    "no_parts": "No parts remain for screening.",
    "source": "Correct the source on each remaining part.",
    "preparation": "Record a preparation for each remaining part in the case history.",
    "slides": "Each remaining part needs a direct slide matching its preparation.",
    "unchecked": "Slide checks are still outstanding.",
    "replacement": "A replacement slide is still due.",
    "away": RETURN_FIRST,
}


class PrimaryState(NamedTuple):
    head_id: int | None
    recorded_by_id: int | None
    recorded_at: datetime | None
    covered: bool
    blockers: list[str]
    route: str | None
    authority_id: int | None
    effective_interpretation_id: int | None
    history_id: int | None
    move_sequence: int
    merge_sequence: int
    hold_sequence: int
    material_sequence: int
    dispatch_sequence: int
    return_sequence: int
    part_ids: list[int] | None
    checked: list[list[int]] | None


def primary_state(case_id):
    """Internal to a scoped reading, or a write holding the case and its material."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM cytology_primary_state(%s)", [case_id])
        row = cursor.fetchone()
    return PrimaryState(*row) if row else None


def primary_queue(queue, user_id=None):
    """A condition on an already authorized open-case queryset."""
    if queue not in ("gynecology", "confirmation", "direct") or (
        queue == "direct" and not valid_id(user_id)
    ):
        raise ValueError("Choose a screening queue and the author for a direct release.")
    matches = Func(
        "case_id",
        Value(queue),
        Value(user_id, output_field=BigIntegerField()),
        function="cytology_primary_queue",
        output_field=BooleanField(),
    )
    return Q(Exists(GynecologyWorkflow.objects.filter(matches, case_id=OuterRef("pk"))))


def screening_time():
    """Time of the current entry on the confirmation or direct release list."""
    head = GynecologyScreen.objects.filter(case_id=OuterRef("pk")).order_by("-number")
    return Subquery(head.values("recorded_at")[:1])


@dataclass(frozen=True, slots=True)
class Selection:
    pk: int
    choice_id: int
    sequence: int
    code: str
    wording: str
    is_negative: bool
    allow_release: bool


@dataclass(frozen=True, slots=True)
class ReviewedSlide:
    slide_id: int
    number: int
    code: str
    revision: int
    checked: bool


@dataclass(frozen=True, slots=True)
class CurrentPart:
    part_id: int
    designator: str
    site_text: str
    part_revision: int
    preparation: str
    rejected: bool
    slides: tuple[ReviewedSlide, ...]


@dataclass(frozen=True, slots=True)
class ScreenedPart:
    part_id: int
    designator: str
    part_revision: int
    adequacy: Selection
    slides: tuple[ReviewedSlide, ...]


@dataclass(frozen=True, slots=True)
class ScreeningEntry:
    pk: int
    number: int
    previous_id: int | None
    action: str
    action_label: str
    recorded_by_id: int
    recorder: str
    recorded_at: datetime
    reason: str
    case_revision: int
    history_id: int
    interpretation: Selection | None
    parts: tuple[ScreenedPart, ...]


@dataclass(frozen=True, slots=True)
class PrimaryReview:
    parts: tuple[CurrentPart, ...]
    history: tuple[ScreeningEntry, ...]
    current: ScreeningEntry | None
    route: str | None
    reasons: tuple[str, ...]
    evidence: str
    correction_evidence: str
    void_evidence: str

    @property
    def head(self):
        return self.history[0] if self.history else None


@sensitive_variables()
def _parts(case_id):
    _, methods = gynecology.latest_preparations(case_id)
    parts = gynecology._sources(case_id, methods)
    slides = defaultdict(list)
    active = Slide.objects.filter(part__case_id=case_id, rejected_at=None).order_by("number")
    for pk, part, letter, number, revision, checked_at in active.values_list(
        "pk", "part_id", "part__designator", "number", "revision", "checked_at"
    ):
        slides[part].append(
            ReviewedSlide(pk, number, slide_code(letter, None, number), revision, bool(checked_at))
        )
    return tuple(
        CurrentPart(
            p.part_id,
            p.designator,
            p.site_text,
            p.part_revision,
            p.preparation,
            p.rejected,
            () if p.rejected else tuple(slides[p.part_id]),
        )
        for p in parts
    )


@sensitive_variables()
def _history(case_id, *, only_id=None):
    rows = GynecologyScreen.objects.filter(case_id=case_id)
    if only_id is not None:
        rows = rows.filter(pk=only_id)
    records = list(rows.order_by("-number"))
    if not records:
        return ()
    ids = {
        pk
        for record in records
        for pk in (record.interpretation_id, *record.adequacies.values())
        if pk is not None
    }
    selected = {
        values[0]: Selection(*values)
        for values in GynecologyChoiceRevision.objects.filter(pk__in=ids).values_list(
            "pk", "choice_id", "sequence", "code", "wording", "is_negative", "allow_release"
        )
    }
    rosters = defaultdict(dict)
    links = GynecologyScreenSlide.objects.filter(screening__in=rows).order_by(
        "part__sequence", "number"
    )
    for row, part, letter, revision, slide, number, step in links.values_list(
        "screening_id",
        "part_id",
        "part__designator",
        "part_revision",
        "slide_id",
        "number",
        "revision",
    ):
        slides = rosters[row].setdefault((part, letter, revision), [])
        slides.append(ReviewedSlide(slide, number, slide_code(letter, None, number), step, True))
    return tuple(
        ScreeningEntry(
            s.pk,
            s.number,
            s.previous_id,
            s.action,
            s.get_action_display(),
            s.recorded_by_id,
            s.recorder,
            s.recorded_at,
            s.reason,
            s.case_revision,
            s.history_id,
            selected.get(s.interpretation_id),
            tuple(
                ScreenedPart(
                    part, letter, revision, selected[s.adequacies[str(part)]], tuple(slides)
                )
                for (part, letter, revision), slides in rosters[s.pk].items()
            ),
        )
        for s in records
    )


def _actions(actor, case, state, selection):
    if state.blockers or case.is_closed or not can_screen(actor):
        return {}
    actions = (
        (PrimaryAction.CORRECT, PrimaryAction.VOID)
        if state.covered and state.recorded_by_id == actor.pk
        else (PrimaryAction.SCREEN,)
    )
    context = (
        actor.pk,
        name_of(actor),
        case,
        state,
        selection,
        Assignment.objects.filter(case_id=case.pk).count(),
        issue_sequence(case.pk),
    )
    return {
        action: salted_hmac(
            "cytology.primary", repr((context, action.value)), algorithm="sha256"
        ).hexdigest()
        for action in actions
    }


@one_reading()
@sensitive_variables()
def review(user, case_id):
    """Current facts, private screening history and allowed actions for the case page."""
    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    actor = (
        User.objects.filter(pk=user.pk)
        .only("is_active", "client_id", "username", "first_name", "last_name")
        .first()
    )
    if actor is None:
        raise PermissionDenied
    require_reviewer(actor)
    case = gynecology._case(actor, case_id)
    if case is None:
        return None
    state = primary_state(case.pk)
    history = _history(case.pk)
    from .rescreen import rescreen_state

    selection = rescreen_state(case.pk)
    tokens = _actions(actor, case, state, selection)
    return PrimaryReview(
        _parts(case.pk),
        history,
        history[0] if state.covered else None,
        selection.route,
        tuple(BLOCKERS[reason] for reason in state.blockers),
        tokens.get("screen", ""),
        tokens.get("correct", ""),
        tokens.get("void", ""),
    )


def _stale():
    raise ValidationError(
        "The case or screening changed. Reopen the case and review the screening.", code="stale"
    )


def _selections(action, interpretation_id, adequacies):
    if action == PrimaryAction.VOID:
        if interpretation_id is not None or adequacies not in (None, {}):
            raise ValidationError("Give only the reason for voiding the screening.")
        return {}
    if not valid_id(interpretation_id):
        raise ValidationError({"interpretation": "Choose an interpretation."})
    if (
        not isinstance(adequacies, dict)
        or not adequacies
        or not all(valid_id(key) and valid_id(value) for key, value in adequacies.items())
    ):
        raise ValidationError("Choose an adequacy description for each remaining part.")
    selections = hold_choices([interpretation_id, *adequacies.values()])
    if selections[interpretation_id].kind != GynecologyKind.INTERPRETATION:
        raise ValidationError({"interpretation": "Choose an interpretation."})
    if any(selections[pk].kind != GynecologyKind.ADEQUACY for pk in adequacies.values()):
        raise ValidationError("Choose an adequacy description for each remaining part.")
    return {str(part_id): revision for part_id, revision in adequacies.items()}


def _corrected_interpretation(state, prior, interpretation_id, selected):
    # A compatible catalog edit can change a revision key without changing
    # the selection. An adequacy correction cannot promote an interpretation
    # whose original revision did not allow direct release.
    if interpretation_id != state.effective_interpretation_id:
        return interpretation_id
    parents = dict(
        GynecologyChoiceRevision.objects.filter(
            pk__in=(*prior.adequacies.values(), *selected.values())
        ).values_list("pk", "choice_id")
    )
    if all(parents[key] == parents[selected[part]] for part, key in prior.adequacies.items()):
        raise ValidationError("Change a selection before saving a correction.", code="unchanged")
    return prior.interpretation_id


@sensitive_variables()
def _locked(actor, case_id, action, evidence):
    patient_id = hold_patient_key(actor, case_id)
    lock_case_parts(actor=actor, case_id=case_id)
    case = gynecology._case(actor, case_id)
    if case is None or case.patient_id != patient_id:
        _stale()
    list(
        Slide.objects.filter(part__case_id=case_id)
        .order_by("pk")
        .select_for_update(of=("self",))
        .values_list("pk", flat=True)
    )
    prior = (
        GynecologyScreen.objects.filter(case_id=case_id)
        .order_by("-number")
        .select_for_update()
        .first()
    )
    require_screener(actor)
    state = primary_state(case_id)
    from .rescreen import rescreen_state

    expected = _actions(actor, case, state, rescreen_state(case_id)).get(action)
    if not expected or not constant_time_compare(expected, evidence):
        _stale()
    return case, state, prior


@sensitive_variables()
def _append(actor, case, state, prior, action, interpretation_id, adequacies, reason):
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_primary_audited DEFERRED")
    row = GynecologyScreen.objects.create(
        case_id=case.pk,
        case_revision=case.revision,
        patient_id=case.patient_id,
        move_sequence=state.move_sequence,
        merge_sequence=state.merge_sequence,
        history_id=state.history_id,
        hold_sequence=state.hold_sequence,
        material_sequence=state.material_sequence,
        number=prior.number + 1 if prior else 1,
        previous=prior,
        action=action,
        interpretation_id=interpretation_id,
        adequacies=adequacies,
        recorded_by=actor,
        recorder=name_of(actor),
        reason=reason,
    )
    record_event(
        actor=actor,
        action=EVENTS[action],
        obj=row,
        after={"case": row.case_id, "number": row.number, "previous": row.previous_id},
        reason=row.reason,
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_primary_audited IMMEDIATE")
        cursor.execute("SET CONSTRAINTS cytology_primary_audited DEFERRED")
    return row


@transaction.atomic
@sensitive_variables()
def record_primary(
    *,
    actor,
    case_id,
    evidence,
    interpretation_id=None,
    adequacies=None,
    action="screen",
    reason="",
    higher_risk=False,
):
    """Append one screening, the current author's correction, or an attributed void."""
    if not at_read_committed():
        raise ValidationError("Primary screening requires READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_screener(current)
    if action not in PrimaryAction.values:
        raise ValidationError("Choose a screening action.")
    if not isinstance(evidence, str) or len(evidence) != 64 or not evidence.isascii():
        _stale()
    if type(higher_risk) is not bool or (higher_risk and action == PrimaryAction.VOID):
        raise ValidationError("Check the higher-risk selection before saving.")
    if action == PrimaryAction.SCREEN:
        hold_workload(current.pk)
    from . import rescreen

    rescreen.hold_selection()
    selected = _selections(action, interpretation_id, adequacies)
    case, state, prior = _locked(current, case_id, action, evidence)
    if action != PrimaryAction.VOID and set(adequacies) != set(state.part_ids):
        raise ValidationError("Choose one adequacy description for each remaining part.")
    reason = _text("reason", reason, REASON_MAX)
    if prior and not reason:
        raise ValidationError({"reason": "Give a reason for the new entry."})
    if not prior and reason:
        raise ValidationError({"reason": "A first screening has no reason for a change."})
    if action == PrimaryAction.CORRECT:
        interpretation_id = _corrected_interpretation(state, prior, interpretation_id, selected)
    try:
        rescreen.defer_selection()
        row = _append(current, case, state, prior, action, interpretation_id, selected, reason)
        rescreen.register_primary(current, row, higher_risk)
        return row
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        workload_error(constraint)
        if constraint == "cytology_primary_time":
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        if constraint == "cytology_primary_valid":
            _stale()
        raise
