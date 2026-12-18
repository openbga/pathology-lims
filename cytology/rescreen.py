"""Administrative selection, independent result history and category decisions.

One shared reading drives the review page, both queues and release. The page
records its case read. Keep the random order private even from the person who
closes a group.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor, try_hold_access
from accounts.models import User
from cases.models import Case
from cases.services import lock_case_parts
from catalog.gynecology import hold_choices
from catalog.models import GynecologyKind
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.lab_profile import can_manage
from core.signoffs import name_of
from custody.material import valid_id
from histology.models import Slide
from jobs.actor import system_account
from jobs.locks import share_lock
from patients.models import Patient

from . import gynecology, primary
from .gynecology_models import REASON_MAX
from .models import (
    GynecologyScreen,
    RescreenAction,
    RescreenDecision,
    RescreenDraw,
    RescreenEnrollment,
    RescreenMark,
    RescreenPolicy,
    RescreenResult,
)
from .permissions import can_rescreen, can_screen
from .screening import _text
from .workload import hold_workload, workload_error
from .workload_selectors import can_supervise


class RescreenState(NamedTuple):
    primary_id: int | None
    primary_author_id: int | None
    primary_at: datetime | None
    covered: bool
    policy_id: int | None
    percent: int | None
    enrollment_id: int | None
    enrolled_by_id: int | None
    mark_id: int | None
    draw_id: int | None
    supplement_id: int | None
    deadline: datetime | None
    selected_at: datetime | None
    result_id: int | None
    result_at: datetime | None
    result_interpretation_id: int | None
    result_effective_id: int | None
    decision_id: int | None
    decision_at: datetime | None
    stage: str
    route: str | None
    interpretation_id: int | None
    effective_interpretation_id: int | None
    recorded_at: datetime | None


def rescreen_state(case_id):
    """Internal to an authorized case reading, or a write holding the material."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM cytology_rescreen_state(%s)", [case_id])
        row = cursor.fetchone()
    return RescreenState(*row) if row else None


@dataclass(frozen=True, slots=True, repr=False)
class Review:
    state: RescreenState
    primary: primary.ScreeningEntry | None
    mark: RescreenMark | None
    results: tuple[RescreenResult, ...]
    decisions: tuple[RescreenDecision, ...]
    result: RescreenResult | None
    decision: RescreenDecision | None
    evidence: str
    correction_evidence: str
    void_evidence: str
    decision_evidence: str
    mark_evidence: str
    expected_group: str


def _stale():
    raise ValidationError(
        "The case or review changed. Reopen the case and review the latest entries.", code="stale"
    )


def _check(evidence, expected):
    if (
        not expected
        or not isinstance(evidence, str)
        or not evidence.isascii()
        or len(evidence) != 64
        or not constant_time_compare(expected, evidence)
    ):
        _stale()


def _reason(value):
    reason = _text("reason", value, REASON_MAX)
    if not reason:
        raise ValidationError({"reason": "Give a reason for this entry."})
    return reason


def _actor(user, *, write=False):
    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    if write and not at_read_committed():
        raise ValidationError("Rescreening changes require READ COMMITTED isolation.")
    actor = hold_actor(user) if write else User.objects.filter(pk=user.pk).first()
    if actor is None:
        raise PermissionDenied
    return actor


def _can_draw(actor):
    return can_screen(actor) or can_rescreen(actor) or can_supervise(actor)


def hold_selection():
    """Serialize group membership, marks and policy after any workload lock."""
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the selection inside its transaction.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT cytology_hold_selection()")


@sensitive_variables()
def _append(model, actor, after, **values):
    # Like workload records, pair the fresh event and the exact row at INSERT.
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [model._meta.db_table])
        pk = cursor.fetchone()[0]
    row = model(pk=pk, recorded_by=actor, recorder=name_of(actor), **values)
    row.audit_event = record_event(
        actor=actor, action=model._meta.label_lower, obj=row, after=after
    )
    try:
        row.save(force_insert=True)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        workload_error(constraint)
        if constraint == "cytology_rescreen_time":
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        if constraint == "cytology_rescreen_grant":
            raise PermissionDenied from None
        if constraint in ("cytology_rescreen_valid", "cytology_rescreen_group"):
            _stale()
        raise
    return row


class _Group(NamedTuple):
    group_id: int
    policy_id: int
    members: list[int]
    deadline: datetime
    due: bool


def _pending():
    with connection.cursor() as cursor:
        cursor.execute("SELECT *, deadline <= statement_timestamp() FROM cytology_pending_group()")
        row = cursor.fetchone()
    return _Group(*row) if row else None


def _draw(actor, group, cause):
    draw = _append(
        RescreenDraw,
        actor,
        {"group": group.group_id},
        group_id=group.group_id,
        policy_id=group.policy_id,
        cause=cause,
    )
    draw.refresh_from_db()
    return draw


def _enroll(actor, policy, case_id, primary_id, *, setup=False):
    group = _pending()
    if group and group.due:
        _draw(actor, group, "setup" if setup else "expired")
        group = None
    _append(
        RescreenEnrollment,
        actor,
        {"case": case_id, "primary": primary_id},
        group_id=group.group_id if group else primary_id,
        policy=policy,
        primary_id=primary_id,
        case_id=case_id,
    )
    if group and len(group.members) == 9:
        _draw(actor, group, "setup" if setup else "full")


def defer_selection():
    """Enclose a primary or policy write and its associated enrollment in one check."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_rescreen_enrolled DEFERRED")


def _check_selection():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_rescreen_enrolled IMMEDIATE")
        cursor.execute("SET CONSTRAINTS cytology_rescreen_enrolled DEFERRED")


@one_reading()
def policy_history(user):
    if not can_manage(_actor(user)):
        raise PermissionDenied
    return tuple(RescreenPolicy.objects.order_by("-sequence"))


@transaction.atomic
@sensitive_variables()
def set_rescreen_policy(*, actor, percent, expected_revision, reason):
    actor = _actor(actor, write=True)
    if not can_manage(actor):
        raise PermissionDenied
    if type(percent) is not int or not 10 <= percent <= 100:
        raise ValidationError({"percent": "Enter a whole number from 10 to 100."})
    hold_selection()
    previous = RescreenPolicy.objects.order_by("-sequence").first()
    sequence = previous.sequence if previous else 0
    if type(expected_revision) is not int or expected_revision != sequence:
        raise ValidationError("The percentage changed. Review the current setting.", code="stale")
    if previous and previous.percent == percent:
        raise ValidationError("Change the percentage before saving.", code="unchanged")
    defer_selection()
    policy = _append(
        RescreenPolicy,
        actor,
        {"sequence": sequence + 1, "previous": previous.pk if previous else None},
        sequence=sequence + 1,
        previous=previous,
        percent=percent,
        reason=_reason(reason),
    )
    if previous:
        group = _pending()
        if group:
            _draw(actor, group, "expired" if group.due else "policy")
    else:
        # Never invent a mark or redraw a closed case at cutover. Keep the
        # first actual negative even after a correction or void.
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.id, cytology_first_negative(c.id) FROM cases_case c
                JOIN cytology_gynecologyworkflow w ON w.case_id = c.id
                WHERE stain_runs_open_case(c.id) AND cytology_first_negative(c.id) IS NOT NULL
                ORDER BY c.id FOR UPDATE OF c
                """
            )
            outstanding = cursor.fetchall()
        for case_id, primary_id in outstanding:
            _enroll(actor, policy, case_id, primary_id, setup=True)
        group = _pending()
        if group:
            _draw(actor, group, "setup")
    _check_selection()
    return policy


def register_primary(actor, row, higher_risk):
    """Called under the current primary's locks, before the selection checks."""
    if row.interpretation_id:
        if higher_risk:
            _mark(actor, row, "")
        if row.interpretation.is_negative:
            policy = RescreenPolicy.objects.order_by("-sequence").first()
            if policy and not RescreenEnrollment.objects.filter(case_id=row.case_id).exists():
                _enroll(actor, policy, row.case_id, row.pk)
    _check_selection()


def _token(action, context):
    return salted_hmac("cytology.rescreen", repr((action, context)), algorithm="sha256").hexdigest()


def _group_token(actor, case, state, group):
    if (
        case.is_closed
        or state.stage != "draw"
        or not group
        or state.enrollment_id not in group.members
    ):
        return ""
    return _token("draw", (actor.pk, case, state, group.group_id, group.members))


@transaction.atomic
def draw_pending(*, actor, case_id, expected_group):
    actor = _actor(actor, write=True)
    if not _can_draw(actor):
        raise PermissionDenied
    hold_selection()
    lock_case_parts(actor=actor, case_id=case_id, part_ids=[])
    case = gynecology._case(actor, case_id)
    if case is None:
        _stale()
    group = _pending()
    _check(expected_group, _group_token(actor, case, rescreen_state(case_id), group))
    return _draw(actor, group, "expired" if group.due else "manual")


@transaction.atomic
def draw_due(now=None):
    """The same database clock as enrollment. Skip a group another writer holds."""
    group = _pending()
    if not group or not group.due:
        return {"draws": 0}
    actor = system_account(nowait=True)
    if actor is None or not try_hold_access([actor.pk]):
        return {"draws": 0, "busy": 1}
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(19627, 0)")
        if not cursor.fetchone()[0]:
            return {"draws": 0, "busy": 1}
    group = _pending()
    if not group or not group.due:
        return {"draws": 0}
    _draw(actor, group, "expired")
    return {"draws": 1}


def _entries(model, case_id):
    related = ["interpretation", "primary__interpretation"]
    if model is RescreenDecision:
        related.extend(("result", "previous"))
    return tuple(model.objects.filter(case_id=case_id).select_related(*related).order_by("-number"))


def _actions(actor, case, state, results, decisions):
    if not state.covered or case.is_closed:
        return {}
    actions = []
    independent = actor.pk not in (state.primary_author_id, state.enrolled_by_id)
    if independent and can_rescreen(actor):
        if state.stage == "waiting":
            actions.append("rescreen")
        if state.result_id and results[0].recorded_by_id == actor.pk:
            actions.extend(("correct", "void"))
    can_correct = (
        state.decision_id
        and results[0].interpretation.choice_id != results[0].primary.interpretation.choice_id
    )
    if (state.stage == "changed" or can_correct) and can_supervise(actor):
        actions.append("decide")
    if (
        not state.mark_id
        and state.enrolled_by_id
        and actor.pk == state.primary_author_id
        and can_screen(actor)
    ):
        actions.append("mark")
    if not actions:
        return {}
    context = (
        actor.pk,
        name_of(actor),
        case,
        state,
        primary.primary_state(case.pk),
        results[0].pk if results else None,
        decisions[0].pk if decisions else None,
    )
    return {action: _token(action, context) for action in actions}


@one_reading()
@sensitive_variables()
def review(user, case_id):
    """The caller records the case access. Only return this review's evidence."""
    actor = _actor(user)
    if not _can_draw(actor):
        raise PermissionDenied
    case = gynecology._case(actor, case_id)
    if case is None:
        return None
    state = rescreen_state(case.pk)
    results = _entries(RescreenResult, case_id)
    decisions = _entries(RescreenDecision, case_id)
    tokens = _actions(actor, case, state, results, decisions)
    group = _pending() if state.stage == "draw" else None
    current = None
    if state.covered and (state.selected_at or can_screen(actor)):
        current = primary._history(case_id, only_id=state.primary_id)[0]
    return Review(
        state,
        current,
        RescreenMark.objects.filter(pk=state.mark_id).first() if state.mark_id else None,
        results,
        decisions,
        results[0] if state.result_id else None,
        decisions[0] if state.decision_id else None,
        tokens.get("rescreen", ""),
        tokens.get("correct", ""),
        tokens.get("void", ""),
        tokens.get("decide", ""),
        tokens.get("mark", ""),
        _group_token(actor, case, state, group),
    )


@sensitive_variables()
def _locked(actor, case_id, evidence, action, interpretation_id=None):
    """Take all choice parents together, then the patient, case and material."""
    case = gynecology._case(actor, case_id)
    if case is None:
        _stale()
    before = rescreen_state(case_id)
    if not before.covered:
        _stale()
    screen = GynecologyScreen.objects.get(pk=before.primary_id)
    ids = {screen.interpretation_id, *screen.adequacies.values()}
    if before.result_interpretation_id:
        ids.add(before.result_interpretation_id)
    if interpretation_id is not None:
        ids.add(interpretation_id)
    heads = hold_choices(ids, compatible=True)
    if action in ("rescreen", "correct"):
        choice = heads[interpretation_id]
        if choice.kind != GynecologyKind.INTERPRETATION or choice.pk != interpretation_id:
            raise ValidationError({"interpretation": "Choose a current interpretation."})
    if not share_lock(Patient, [case.patient_id]):
        _stale()
    lock_case_parts(actor=actor, case_id=case_id)
    list(
        Slide.objects.filter(part__case_id=case_id)
        .order_by("pk")
        .select_for_update(of=("self",))
        .values_list("pk", flat=True)
    )
    current = gynecology._case(actor, case_id)
    state = rescreen_state(case_id)
    if current != case or state != before:
        _stale()
    results = _entries(RescreenResult, case_id)
    decisions = _entries(RescreenDecision, case_id)
    _check(evidence, _actions(actor, case, state, results, decisions).get(action))
    return screen, state, results, decisions


def _mark(actor, screen, reason):
    if not GynecologyScreen.objects.filter(
        case_id=screen.case_id, interpretation__is_negative=True
    ).exists():
        raise ValidationError("A higher-risk mark requires a negative screening on this case.")
    if RescreenMark.objects.filter(case_id=screen.case_id).exists():
        raise ValidationError("This case already has a higher-risk mark.", code="unchanged")
    mark = _append(
        RescreenMark,
        actor,
        {"case": screen.case_id, "number": 1, "previous": None},
        case_id=screen.case_id,
        case_revision=Case.objects.values_list("revision", flat=True).get(pk=screen.case_id),
        patient_id=screen.patient_id,
        primary=screen,
        reason=reason,
    )
    mark.refresh_from_db()
    return mark


@transaction.atomic
@sensitive_variables()
def mark_higher_risk(*, actor, case_id, evidence, reason):
    actor = _actor(actor, write=True)
    if not can_screen(actor):
        raise PermissionDenied
    hold_selection()
    screen, *_ = _locked(actor, case_id, evidence, "mark")
    return _mark(actor, screen, _reason(reason))


def _revision(model, actor, screen, history, reason, **values):
    previous = history[0] if history else None
    number = previous.number + 1 if previous else 1
    return _append(
        model,
        actor,
        {"case": screen.case_id, "number": number, "previous": previous.pk if previous else None},
        case_id=screen.case_id,
        case_revision=Case.objects.values_list("revision", flat=True).get(pk=screen.case_id),
        patient_id=screen.patient_id,
        primary=screen,
        number=number,
        previous=previous,
        reason=reason,
        **values,
    )


@transaction.atomic
@sensitive_variables()
def record_rescreen(*, actor, case_id, evidence, interpretation_id, reason="", action="rescreen"):
    actor = _actor(actor, write=True)
    if not can_rescreen(actor):
        raise PermissionDenied
    if action not in RescreenAction.values:
        raise ValidationError("Choose a rescreening action.")
    if action == "void":
        if interpretation_id is not None:
            raise ValidationError("Give only the reason for voiding the rescreen.")
    elif not valid_id(interpretation_id):
        raise ValidationError({"interpretation": "Choose an interpretation."})
    if action == "rescreen":
        hold_workload(actor.pk)
    screen, state, results, _ = _locked(actor, case_id, evidence, action, interpretation_id)
    if action == "correct" and interpretation_id == state.result_effective_id:
        raise ValidationError("Choose a different interpretation.", code="unchanged")
    return _revision(
        RescreenResult,
        actor,
        screen,
        results,
        _reason(reason) if results else _text("reason", reason, REASON_MAX),
        action=action,
        interpretation_id=interpretation_id,
    )


@transaction.atomic
@sensitive_variables()
def decide_rescreen(*, actor, case_id, evidence, interpretation_id, reason):
    actor = _actor(actor, write=True)
    if not can_supervise(actor):
        raise PermissionDenied
    if not valid_id(interpretation_id):
        raise ValidationError({"interpretation": "Choose an interpretation."})
    screen, state, results, decisions = _locked(actor, case_id, evidence, "decide")
    allowed = {screen.interpretation_id, state.result_interpretation_id}
    if results[0].interpretation.choice_id == screen.interpretation.choice_id:
        allowed = {screen.interpretation_id}
    if interpretation_id not in allowed:
        raise ValidationError({"interpretation": "Choose the primary or rescreen interpretation."})
    if state.decision_id and decisions[0].interpretation_id == interpretation_id:
        raise ValidationError("Choose a different interpretation.", code="unchanged")
    return _revision(
        RescreenDecision,
        actor,
        screen,
        decisions,
        _reason(reason),
        result_id=state.result_id,
        interpretation_id=interpretation_id,
    )
