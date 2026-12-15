"""The scoped gynecologic screening record and its entry forms."""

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
from signout.selectors import assignment_history, current_of

from .gynecology import history_for_case
from .gynecology_forms import METHOD_LABELS
from .models import PrimaryAction, RescreenPolicy
from .permissions import can_confirm_screening, can_screen, require_reviewer, require_screener
from .primary import record_primary, review
from .primary_forms import PrimaryForm
from .rescreen import rescreen_state
from .rescreen_views import STAGE_LABELS, rescreening_link
from .workload_selectors import rolling_summary

CASE = "cytology:gynecology"
ACTION = "cytology:gynecology-action"
TITLE = "Gynecologic screening"
ACTION_LABELS = {
    PrimaryAction.SCREEN: ("Record screening", "Screening recorded."),
    PrimaryAction.CORRECT: ("Correct screening", "Screening corrected."),
    PrimaryAction.VOID: ("Void screening", "Screening voided."),
}
NEW = "Record new screening"
RELEASE_STATUS = {
    "confirmation": "Awaiting confirmation by a pathologist other than the screener.",
    "direct": "Awaiting release by the screener.",
}
STALE = "The case, screening, or choices changed. Open the action again to review current details."
INCOMPLETE = "The form submission was incomplete. Open the action again before saving."
NO_CHOICES = (
    "The laboratory needs active Gynecologic adequacy and Gynecologic interpretation choices "
    "before screening can be recorded. Ask a laboratory supervisor or administrator to set up "
    "the missing choices."
)


def _read(request, pk, *, editing=False):
    reader = reading_account(request)
    if editing:
        require_screener(reader)
    else:
        require_reviewer(reader)
    facts = case_facts(reader, pk, records=True)
    if facts is None or not facts.gynecology_workflow:
        raise Http404("No such gynecologic case.")
    screening = review(reader, pk)
    if screening is None:
        raise Http404("No such gynecologic case.")
    return reader, facts, screening


def _title(action, screening):
    return NEW if action == PrimaryAction.SCREEN and screening.head else ACTION_LABELS[action][0]


def _options():
    return (
        tuple(offered(GynecologyKind.INTERPRETATION)),
        tuple(offered(GynecologyKind.ADEQUACY)),
    )


def _token(screening, action, options):
    evidence = {
        PrimaryAction.SCREEN: screening.evidence,
        PrimaryAction.CORRECT: screening.correction_evidence,
        PrimaryAction.VOID: screening.void_evidence,
    }[action]
    if not evidence or (action != PrimaryAction.VOID and not all(options)):
        return "", evidence
    key = (evidence, tuple(tuple(row.pk for row in rows) for rows in options))
    return salted_hmac("cytology.primary.form", repr(key), algorithm="sha256").hexdigest(), evidence


def _post_matches(signed, data):
    tokens = data.getlist("evidence")
    return bool(
        signed
        and len(tokens) == 1
        and len(tokens[0]) == 64
        and constant_time_compare(tokens[0], signed)
    )


def _context(request, reader, facts, screening, action=None):
    case_url = reverse("cases:detail", args=[facts.pk])
    screening_url = reverse(CASE, args=[facts.pk])
    title = TITLE if action is None else _title(action, screening)
    crumbs = [("Cases", reverse("cases:list")), (facts.number, case_url)]
    if action is not None:
        crumbs.append((TITLE, screening_url))
    menu = menu_reading(request, reader)
    queue_reader = can_screen(reader) or can_confirm_screening(reader, menu["user_capabilities"])
    return {
        "page_title": title,
        "nav_item": "screening" if queue_reader else "cases",
        "crumbs": [*crumbs, (title, None)],
        "case_id": facts.pk,
        "case_status": facts.status_label,
        "case_number": facts.number,
        "case_url": case_url,
        "screening_url": screening_url,
        "demonstration": facts.is_demonstration,
        "closed": is_closed(facts.status),
        "can_screen": can_screen(reader),
        "screening": screening,
        "part_rows": [(part, METHOD_LABELS.get(part.preparation)) for part in screening.parts],
        **menu,
    }


def _header(facts, screening, actions, release):
    if is_closed(facts.status):
        return actions, None
    bench = ("Staining and checking", reverse("histology:staining-case", args=[facts.pk]), "")
    if "release_url" in release:
        primary = ("Review gynecologic report", release["release_url"], "")
    elif "take_url" in release:
        primary = (release["take_label"], release["take_url"], "")
    elif actions:
        primary = actions.pop()
    elif any(not part.rejected and not part.slides for part in screening.parts):
        primary = ("Slides", reverse("histology:slides", args=[facts.pk]), "")
    elif any(not slide.checked for part in screening.parts for slide in part.slides):
        primary = bench
    else:
        primary = None
    if primary != bench:
        actions.append(bench)
    return actions, primary


def _render(request, facts, template, context, *, status=200):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, f"cytology/{template}.html", context, status=status)


def _release(reader, facts, screening, capabilities):
    """Offer only the release route the reader could use, or its assignment action."""
    if not screening.current:
        return {}
    if screening.route == "direct":
        return (
            {"release_url": reverse("reports:gynecology-sign", args=[facts.pk])}
            if screening.current.recorded_by_id == reader.pk
            else {}
        )
    if (
        screening.route != "confirmation"
        or screening.current.recorded_by_id == reader.pk
        or not can_confirm_screening(reader, capabilities)
    ):
        return {}
    current = current_of(assignment_history(reader, facts.pk))
    if current and current.pathologist_pk == reader.pk:
        return {"release_url": reverse("reports:gynecology-sign", args=[facts.pk])}
    return {
        "take_label": "Take over" if current else "Take this case",
        "take_url": reverse("signout:take", args=[facts.pk]),
    }


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def gynecology_page(request, pk):
    with one_reading():
        reader, facts, screening = _read(request, pk)
        context = _context(request, reader, facts, screening)
        history = history_for_case(reader, pk)
        selection = rescreen_state(pk)
        options = _options() if can_screen(reader) and not context["closed"] else ((), ())
        actions = [
            (_title(action, screening), reverse(ACTION, args=[pk, action]), action)
            for action in (PrimaryAction.VOID, PrimaryAction.CORRECT, PrimaryAction.SCREEN)
            if _token(screening, action, options)[0]
        ]
        capabilities = context["user_capabilities"]
        release = _release(reader, facts, screening, capabilities)
        secondary, primary = _header(facts, screening, actions, release)
        context.update(
            requisition_history=history.current if history else None,
            release_status=(
                RELEASE_STATUS.get(screening.route)
                if screening.current and not context["closed"]
                else None
            ),
            earlier=tuple(entry for entry in screening.history if entry != screening.current),
            rescreen_url=rescreening_link(reader, pk, state=selection),
            rescreen_stage=selection.stage,
            rescreen_label=STAGE_LABELS.get(selection.stage),
            selection_deadline=selection.deadline,
            laboratory_zone=laboratory_zone(),
            can_manage_policy=can_manage(reader),
            secondary_actions=secondary,
            primary_action=primary,
            needs_choices=can_screen(reader) and not context["closed"] and not all(options),
            no_choices=NO_CHOICES,
        )
    return _render(request, facts, "gynecology_screening", context)


def _blocked(screening, options, action):
    if screening.reasons:
        return " ".join(screening.reasons)
    if action != PrimaryAction.VOID and not all(options):
        return NO_CHOICES
    return "This action is unavailable for the current screening."


def _complete(form, data):
    return (set(form.fields) - {"higher_risk"}) <= data.keys() and all(
        len(values) == 1 and (name in form.fields or name == "csrfmiddlewaretoken")
        for name, values in data.lists()
    )


def _form(data, action, screening, signed, options, selection):
    return PrimaryForm(
        data,
        action=action,
        review=screening,
        evidence=signed,
        interpretations=options[0],
        adequacies=options[1],
        selection=selection,
    )


def _errors(form, error):
    for name, errors in (
        error.error_dict.items() if hasattr(error, "error_dict") else [(None, error.error_list)]
    ):
        form.add_error(name if name in form.fields else None, errors)


def _action_context(request, reader, facts, screening, action, *, blocked="", form=None):
    return {
        **_context(request, reader, facts, screening, action),
        "blocked": blocked,
        "form": form,
        "destructive": action == PrimaryAction.VOID,
        "policy_unconfigured": bool(
            form and "higher_risk" in form.fields and not RescreenPolicy.objects.exists()
        ),
        "can_manage_policy": can_manage(reader),
        "recorder_note": f"Recorded as {name_of(reader)}.",
        "workload_state": (
            rolling_summary(reader, timezone.now())[0]
            if action == PrimaryAction.SCREEN and not blocked
            else None
        ),
    }


def _action(request, pk, action):
    with one_reading():
        reader, facts, screening = _read(request, pk, editing=True)
        options = ((), ()) if action == PrimaryAction.VOID else _options()
        signed, evidence = _token(screening, action, options)
        selection = rescreen_state(pk)
        if request.method != "POST":
            context = _action_context(
                request,
                reader,
                facts,
                screening,
                action,
                blocked="" if signed else _blocked(screening, options, action),
                form=_form(None, action, screening, signed, options, selection) if signed else None,
            )
    if request.method != "POST":
        return _render(request, facts, "gynecology_screening_action", context)

    data = request.POST
    matches = _post_matches(signed, data)
    form = _form(data, action, screening, signed, options, selection) if matches else None
    complete = bool(form is not None and not request.FILES and _complete(form, data))
    refusal = None
    if complete and form.is_valid():
        try:
            record_primary(
                actor=reader, case_id=pk, action=action, evidence=evidence, **form.selections()
            )
        except ValidationError as error:
            refusal = error
        else:
            messages.success(request, ACTION_LABELS[action][1])
            return redirect(CASE, pk=pk)

    # Reauthorize before echoing values. A change to the patient or reviewed facts invalidates
    # the old form, including reasons typed while the page was open.
    with one_reading():
        reader, facts, screening = _read(request, pk, editing=True)
        options = ((), ()) if action == PrimaryAction.VOID else _options()
        signed, _ = _token(screening, action, options)
        stale = (
            not matches
            or not _post_matches(signed, data)
            or (getattr(refusal, "code", None) in {"changed", "stale"})
        )
        blocked = ""
        if stale:
            blocked = STALE if signed else _blocked(screening, options, action)
        elif not complete:
            blocked = INCOMPLETE
        elif refusal:
            _errors(form, refusal)
        context = _action_context(
            request,
            reader,
            facts,
            screening,
            action,
            blocked=blocked,
            form=None if blocked else form,
        )
    return _render(
        request, facts, "gynecology_screening_action", context, status=409 if blocked else 200
    )


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def gynecology_action(request, pk, action):
    if action not in ACTION_LABELS:
        raise Http404("No such screening action.")
    try:
        return _action(request, pk, action)
    except (PermissionDenied, Http404) as error:
        if request.headers.get("X-VR-Form") == "1":
            status = 403 if isinstance(error, PermissionDenied) else 404
            return HttpResponse(status=status, headers={"HX-Redirect": request.path})
        raise
