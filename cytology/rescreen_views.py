"""Scoped rescreening detail, attributed actions and laboratory policy."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods, require_safe

from cases.days import laboratory_zone
from cases.models import Case
from cases.selectors import case_facts
from cases.status import is_closed
from catalog.gynecology import offered
from catalog.models import GynecologyKind
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile import can_manage
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.signoffs import name_of

from .permissions import can_rescreen, can_review, can_screen
from .rescreen import (
    decide_rescreen,
    draw_pending,
    mark_higher_risk,
    policy_history,
    record_rescreen,
    rescreen_state,
    review,
    set_rescreen_policy,
)
from .rescreen_forms import RescreenActionForm, RescreenPolicyForm
from .workload_selectors import can_supervise, rolling_summary

DETAIL = "cytology:rescreen"
ACTION = "cytology:rescreen-action"
TITLE = "Gynecologic rescreening"
POLICY = "cytology:rescreen-policy"
POLICY_TITLE = "Rescreening policy"
ACTIONS = {
    "void": ("Void rescreen", "Rescreen voided.", "void_evidence"),
    "correct": ("Correct rescreen", "Rescreen corrected.", "correction_evidence"),
    "mark": ("Mark higher risk", "Higher-risk mark recorded.", "mark_evidence"),
    "draw": ("Draw now", "Selection completed.", "expected_group"),
    "decide": ("Record decision", "Decision recorded.", "decision_evidence"),
    "rescreen": ("Record rescreen", "Rescreen recorded.", "evidence"),
}
STAGE_LABELS = {
    "setup": "Rescreening policy required",
    "draw": "Awaiting selection",
    "waiting": "Awaiting independent rescreen",
    "changed": "Awaiting supervisory decision",
}
BLOCKED = "This action is unavailable for the current case and review."
STALE = "The case, review or choices changed. Return to the case and review the current entries."
INCOMPLETE = "The submission was incomplete. Return to the case and open the action again."
NO_CHOICES = (
    "Ask a laboratory supervisor or administrator to set up an active "
    "gynecologic interpretation choice."
)
NO_DIFFERENT_INTERPRETATION = "No different active interpretation is available for this correction."


def rescreening_link(reader, case_id, *, state=None):
    """A case-scoped link. Only call for a case already read within the gynecologic workflow."""
    if can_screen(reader) or can_rescreen(reader) or can_supervise(reader):
        state = state or rescreen_state(case_id)
        if state and state.enrolled_by_id is not None:
            return reverse(DETAIL, args=[case_id])
    return ""


def _read(request, pk):
    reader = reading_account(request)
    if not (can_screen(reader) or can_rescreen(reader) or can_supervise(reader)):
        raise PermissionDenied
    facts = case_facts(reader, pk, records=True)
    if facts is None or not facts.gynecology_workflow:
        raise Http404("No such rescreening record.")
    reading = review(reader, pk)
    if reading is None or reading.state.enrolled_by_id is None:
        raise Http404("No such rescreening record.")
    return reader, facts, reading


def _action_title(action, reading):
    if action == "decide" and reading.decision:
        return "Correct decision"
    return ACTIONS[action][0]


def _actions(pk, reading):
    return [
        (_action_title(action, reading), reverse(ACTION, args=[pk, action]), action)
        for action, (_, _, evidence) in ACTIONS.items()
        if getattr(reading, evidence)
        and (action != "correct" or _can_change_interpretation(reading, _choices(action, reading)))
        and (action != "decide" or not reading.decision or len(_choices(action, reading)) > 1)
    ]


def _context(request, reader, facts, reading, action=None):
    detail_url = reverse(DETAIL, args=[facts.pk])
    case_url = reverse("cases:detail", args=[facts.pk])
    title = TITLE if action is None else _action_title(action, reading)
    crumbs = [("Cases", reverse("cases:list")), (facts.number, case_url)]
    if action:
        crumbs.append((TITLE, detail_url))
    rescreener, supervisor = can_rescreen(reader), can_supervise(reader)
    return {
        **menu_reading(request, reader),
        "page_title": title,
        "nav_item": "rescreening" if rescreener or supervisor else "cases",
        "crumbs": [*crumbs, (title, None)],
        "case_number": facts.number,
        "case_status": facts.status_label,
        "demonstration": facts.is_demonstration,
        "closed": is_closed(facts.status),
        "reading": reading,
        "stage": reading.state.stage,
        "stage_label": STAGE_LABELS.get(reading.state.stage),
        "action": action,
        "detail_url": detail_url,
        "primary_url": reverse("cytology:gynecology", args=[facts.pk])
        if can_review(reader)
        else "",
        "queue_url": reverse("cytology:rescreening") if rescreener or supervisor else "",
        "can_manage_policy": can_manage(reader),
        "rescreener": rescreener,
        "can_record_workload": rescreener or can_screen(reader),
        "own_primary": reader.pk in (reading.state.enrolled_by_id, reading.state.primary_author_id),
        "laboratory_zone": laboratory_zone(),
        "recorder": name_of(reader),
    }


def _render(request, facts, template, context, *, status=200):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, f"cytology/{template}.html", context, status=status)


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def rescreen_page(request, pk):
    with one_reading():
        reader, facts, reading = _read(request, pk)
        context = _context(request, reader, facts, reading)
        actions = _actions(pk, reading)
        primary_action = actions.pop() if actions else None
        # A void is still presented as destructive when it is the only permitted action.
        if primary_action and primary_action[2] == "void":
            actions.append(primary_action)
            primary_action = None
        context.update(secondary_actions=actions, primary_action=primary_action)
    return _render(request, facts, "rescreen", context)


def _choices(action, reading):
    if action in {"rescreen", "correct"}:
        return tuple((row.pk, row.wording) for row in offered(GynecologyKind.INTERPRETATION))
    if action == "decide" and reading.primary and reading.result:
        primary = reading.primary.interpretation
        result = reading.result.interpretation
        choices = [(primary.pk, f"Primary screening — {primary.wording}")]
        if result.choice_id != primary.choice_id:
            choices.append((result.pk, f"Rescreen — {result.wording}"))
        return tuple(choices)
    return ()


def _can_change_interpretation(reading, choices):
    return any(pk != reading.state.result_effective_id for pk, _ in choices)


def _action_form(action, reading, data=None):
    raw = getattr(reading, ACTIONS[action][2])
    if not raw:
        return None, "", BLOCKED
    choices = _choices(action, reading)
    if action in {"rescreen", "correct", "decide"} and not choices:
        return None, "", NO_CHOICES
    if action == "correct" and not _can_change_interpretation(reading, choices):
        return None, "", NO_DIFFERENT_INTERPRETATION
    if action == "decide" and reading.decision and len(choices) == 1:
        return None, "", "The decision already accepts the interpretation that both entries share."
    token = salted_hmac(
        "cytology.rescreen.form", repr((raw, choices)), algorithm="sha256"
    ).hexdigest()
    form = RescreenActionForm(data, action=action, review=reading, evidence=token, choices=choices)
    return form, raw, ""


def _matches(form, data):
    values = data.getlist("evidence")
    return bool(
        form
        and len(values) == 1
        and len(values[0]) == 64
        and constant_time_compare(values[0], form.initial["evidence"])
    )


def _complete(form, request):
    data = request.POST
    return (
        not request.FILES
        and set(form.fields) <= data.keys()
        and all(
            len(values) == 1 and (name in form.fields or name == "csrfmiddlewaretoken")
            for name, values in data.lists()
        )
    )


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _save(reader, pk, action, values, raw):
    args = {"actor": reader, "case_id": pk}
    if action == "draw":
        draw_pending(**args, expected_group=raw)
        return
    args.update(evidence=raw, reason=values.get("reason", ""))
    if action == "mark":
        mark_higher_risk(**args)
    elif action == "decide":
        decide_rescreen(**args, interpretation_id=values["interpretation"])
    else:
        record_rescreen(**args, action=action, interpretation_id=values.get("interpretation"))


def _action_context(request, reader, facts, reading, action, form, blocked):
    context = _context(request, reader, facts, reading, action)
    if action == "rescreen" and form:
        state, _ = rolling_summary(reader, timezone.now())
        slides = sum(len(part.slides) for part in reading.primary.parts)
        context.update(
            workload_state=state,
            too_many_slides=state.remaining is not None and 0 < state.remaining < slides,
            slide_count=slides,
        )
    return {**context, "form": form, "blocked": blocked, "destructive": action == "void"}


def _read_action(request, pk, action, data=None):
    reader, facts, reading = _read(request, pk)
    allowed = {
        "mark": can_screen,
        "decide": can_supervise,
        "rescreen": can_rescreen,
        "correct": can_rescreen,
        "void": can_rescreen,
    }
    gate = allowed.get(action)
    if gate and not gate(reader):
        raise PermissionDenied
    form, raw, blocked = _action_form(action, reading, data)
    return reader, facts, reading, form, raw, blocked


def _handle_action(request, pk, action):
    if request.method != "POST":
        with one_reading():
            reader, facts, reading, form, _, blocked = _read_action(request, pk, action)
            context = _action_context(request, reader, facts, reading, action, form, blocked)
        return _render(request, facts, "rescreen_action", context)

    with one_reading():
        reader, _, _, form, raw, _ = _read_action(request, pk, action, request.POST)
    matches = _matches(form, request.POST)
    complete = matches and _complete(form, request)
    error = None
    if complete and form.is_valid():
        try:
            _save(reader, pk, action, form.cleaned_data, raw)
        except ValidationError as refusal:
            error = refusal
        else:
            success = ACTIONS[action][1]
            messages.success(request, success)
            return redirect(DETAIL, pk=pk)

    with one_reading():
        reader, facts, reading, latest, _, blocked = _read_action(request, pk, action)
        if latest is not None:
            if (
                not matches
                or not _matches(latest, request.POST)
                or getattr(error, "code", "") == "stale"
            ):
                blocked = STALE
            elif not complete:
                blocked = INCOMPLETE
            elif error:
                _errors(form, error)
        context = _action_context(
            request, reader, facts, reading, action, form if not blocked else None, blocked
        )
    return _render(request, facts, "rescreen_action", context, status=409 if blocked else 200)


def _form_refusal(request, error):
    if request.headers.get("X-VR-Form") == "1":
        status = 403 if isinstance(error, PermissionDenied) else 404
        return HttpResponse(status=status, headers={"HX-Redirect": request.path})
    raise error


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def rescreen_action(request, pk, action):
    try:
        if action not in ACTIONS:
            raise Http404("No such rescreening action.")
        return _handle_action(request, pk, action)
    except (PermissionDenied, Http404) as error:
        return _form_refusal(request, error)


def _policy_context(request, reader, data=None):
    history = policy_history(reader)
    head = history[0] if history else None
    return {
        **menu_reading(request, reader),
        "page_title": POLICY_TITLE,
        "nav_item": "rescreen-policy",
        "crumbs": [("Laboratory profile", reverse("lab-profile")), (POLICY_TITLE, None)],
        "cancel_url": reverse("lab-profile"),
        "form": RescreenPolicyForm(data, head=head),
        "current": head,
        "history": history,
        "laboratory_zone": laboratory_zone(),
        "recorder": name_of(reader),
    }


def _handle_policy(request):
    data = request.POST if request.method == "POST" else None
    with one_reading():
        reader = reading_account(request)
        context = _policy_context(request, reader, data)
    status = 200
    if data is not None:
        form = context["form"]
        error = None
        if not _complete(form, request):
            error = ValidationError(
                "The submission was incomplete. Reopen the policy before saving.", code="stale"
            )
        elif form.is_valid():
            try:
                set_rescreen_policy(actor=reader, **form.cleaned_data)
            except ValidationError as refusal:
                error = refusal
            else:
                messages.success(request, "Rescreening policy saved.")
                return redirect("lab-profile")
        with one_reading():
            reader = reading_account(request)
            context = _policy_context(request, reader, data)
            latest = context["form"].initial["expected_revision"]
            if getattr(error, "code", "") == "stale" or data.get("expected_revision") != str(
                latest
            ):
                status = 409
                context["form"] = None
                context["blocked"] = (
                    "Reopen the policy and review the current percentage before saving."
                )
            elif error:
                _errors(context["form"], error)
    return render(request, "cytology/rescreen_policy.html", context, status=status)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def rescreen_policy(request):
    try:
        return _handle_policy(request)
    except PermissionDenied as error:
        return _form_refusal(request, error)
