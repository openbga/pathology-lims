"""The staff case panel and the gynecologic history editor."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.formsets import DELETION_FIELD_NAME
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_http_methods

from cases.forms import quiet, quiet_formset
from cases.models import NARRATIVE_HELP, Case
from cases.permissions import can_accession, require_accessioner
from cases.selectors import case_facts
from cases.status import CANCELLED, is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information

from .gynecology import history_for_case, record_history
from .gynecology_forms import (
    METHOD_LABELS,
    OTHER_HISTORY_PREFIX,
    GynecologyHistoryForm,
    OtherHistory,
)
from .permissions import can_review
from .rescreen_views import rescreening_link

ROUTE = "cytology:gynecology-history"
RECORD = "Record gynecologic history"
CORRECT = "Correct gynecologic history"
CLOSED = "The case is closed."
SOURCE = "Correct the part source on the case first."
STALE = "The case or its history changed. Reopen the case to review the current history."
INCOMPLETE = "The form submission was incomplete. Reopen the case before trying again."


def _title(history):
    return CORRECT if history.current else RECORD


def _blocked(facts, history):
    if is_closed(facts.status):
        return CLOSED
    if any(not part.rejected and not part.site_text.strip() for part in history.parts):
        return SOURCE
    return ""


def case_panel(user, facts):
    if not facts.gynecology_workflow:
        return None
    history = history_for_case(user, facts.pk)
    if history is None:
        return None
    can_edit = can_accession(user)
    return {
        "toc": ("gynecologic-history-heading", "Gynecologic history"),
        "current": history.current,
        "parts": [(part, METHOD_LABELS.get(part.preparation)) for part in history.parts],
        "earlier": [
            (
                entry,
                [
                    (part.designator, METHOD_LABELS[entry.preparations[part.part_id]])
                    for part in history.parts
                    if part.part_id in entry.preparations
                ],
            )
            for entry in history.history[1:]
        ],
        "edit_url": reverse(ROUTE, args=[facts.pk]) if history.evidence else "",
        "edit_label": _title(history),
        "can_edit": can_edit,
        "blocked": _blocked(facts, history) if can_edit else "",
        "rescreening_url": rescreening_link(user, facts.pk),
        "screening_history_url": reverse("cytology:gynecology", args=[facts.pk])
        if facts.status == CANCELLED and can_review(user)
        else "",
    }


def _read(request, pk):
    reader = reading_account(request)
    require_accessioner(reader)
    facts = case_facts(reader, pk, records=True)
    if facts is None or not facts.gynecology_workflow:
        raise Http404("No such gynecologic case.")
    history = history_for_case(reader, pk)
    if history is None:
        raise Http404("No such gynecologic case.")
    return reader, facts, history


def _matches(history, data):
    tokens = data.getlist("evidence")
    return (
        bool(history.evidence)
        and len(tokens) == 1
        and len(tokens[0]) == len(history.evidence)
        and constant_time_compare(tokens[0], history.evidence)
    )


def _forms(history, data=None):
    return (
        GynecologyHistoryForm(data, history=history),
        OtherHistory(
            data,
            prefix=OTHER_HISTORY_PREFIX,
            initial=history.current.other_history if history.current else None,
        ),
    )


def _complete_submission(form, other, data):
    management = other.management_form
    if not management.is_valid():
        return False
    initial = management.cleaned_data["INITIAL_FORMS"]
    total = management.cleaned_data["TOTAL_FORMS"]
    if initial != len(other.initial or []) or not initial <= total <= OtherHistory.max_num:
        return False

    row_fields = [field for row in other for field in row]
    required = set(form.fields) | {
        management["INITIAL_FORMS"].html_name,
        management["TOTAL_FORMS"].html_name,
        *(field.html_name for field in row_fields if field.name != DELETION_FIELD_NAME),
    }
    allowed = required | {
        *(field.html_name for field in row_fields if field.name == DELETION_FIELD_NAME),
        "csrfmiddlewaretoken",
        "add_history",
        management["MIN_NUM_FORMS"].html_name,
        management["MAX_NUM_FORMS"].html_name,
    }
    # An empty submitted value clears an answer. An absent control is an incomplete submission.
    return required.issubset(data) and all(
        name in allowed and len(values) == 1 for name, values in data.lists()
    )


def _with_added_row(history, data, other):
    total = other.total_form_count()
    if total < OtherHistory.max_num:
        data = data.copy()
        data[f"{OTHER_HISTORY_PREFIX}-TOTAL_FORMS"] = str(total + 1)
    form, other = _forms(history, data)
    return quiet(form), quiet_formset(other)


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _case_url(facts):
    return reverse("cases:detail", args=[facts.pk])


def _context(request, reader, facts, history, blocked, form=None, other=None):
    case_url = _case_url(facts)
    title = _title(history)
    return {
        "page_title": title,
        "crumbs": [("Cases", reverse("cases:list")), (facts.number, case_url), (title, None)],
        "case_status": facts.status_label,
        "case_number": facts.number,
        "demonstration": facts.is_demonstration,
        "cancel_url": case_url,
        "blocked": blocked,
        "form": form,
        "other_history": other,
        "can_add_history": other is not None and other.total_form_count() < OtherHistory.max_num,
        "narrative_help": NARRATIVE_HELP,
        "submit_label": "Save correction" if history.current else "Save history",
        **menu_reading(request, reader),
    }


def _render(request, facts, context, *, status=200):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, "cytology/gynecology_history_form.html", context, status=status)


def _get(request, pk):
    with one_reading():
        reader, facts, history = _read(request, pk)
        blocked = _blocked(facts, history)
        form, other = (None, None) if blocked else _forms(history)
        context = _context(request, reader, facts, history, blocked, form, other)
    return _render(request, facts, context)


def _post(request, pk):
    with one_reading():
        reader, facts, history = _read(request, pk)
    data = request.POST
    form = other = error = None
    complete = False
    matches = _matches(history, data) and not _blocked(facts, history)
    if matches:
        form, other = _forms(history, data)
        complete = _complete_submission(form, other, data) and not request.FILES
        if complete:
            if "add_history" in data:
                form, other = _with_added_row(history, data, other)
            else:
                form_valid = form.is_valid()
                other_valid = other.is_valid()
                if form_valid and other_valid:
                    try:
                        record_history(actor=reader, case_id=pk, **form.values(other))
                    except ValidationError as exc:
                        error = exc
                    else:
                        messages.success(
                            request,
                            "Gynecologic history corrected."
                            if history.current
                            else "Gynecologic history recorded.",
                        )
                        return redirect(_case_url(facts))

    # Before showing any submitted answers, authorize the current reading and compare the
    # evidence again. A change to the case or its history invalidates the old form.
    with one_reading():
        reader, facts, history = _read(request, pk)
        stale = (
            not matches or not _matches(history, data) or getattr(error, "code", None) == "stale"
        )
        if stale or not complete:
            blocked = _blocked(facts, history) or (STALE if stale else INCOMPLETE)
            context = _context(request, reader, facts, history, blocked)
        else:
            if error:
                _errors(form, error)
            if not form.errors and other.total_error_count():
                # Removed rows have no validation errors.
                first = next((field for row in other for field in row if field.errors), None)
                if first is not None:
                    first.field.widget.attrs["autofocus"] = True
            context = _context(request, reader, facts, history, "", form, other)
    return _render(request, facts, context, status=409 if stale or not complete else 200)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def history_editor(request, pk):
    if request.method != "POST":
        return _get(request, pk)
    try:
        return _post(request, pk)
    except (PermissionDenied, Http404) as error:
        if request.headers.get("X-VR-Form") == "1":
            status = 403 if isinstance(error, PermissionDenied) else 404
            return HttpResponse(status=status, headers={"HX-Redirect": request.path})
        raise
