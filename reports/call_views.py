"""Staff call history and forms. Reads and writes authorize separate database readings."""

from contextlib import contextmanager

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from cases.days import laboratory_zone
from cases.models import Case
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from signout.permissions import can_take

from . import calls
from .call_forms import (
    ChangeReasonForm,
    CommunicationForm,
    FindingForm,
    ResultFlagForm,
    call_time,
)
from .call_models import CallEntry, CallKind
from .call_selectors import STALE, call_history, call_review, check_seen

TITLE = "Call log"
ACTIONS = {
    "raise": ("Flag significant finding", "Significant finding flagged."),
    "flag": ("Flag clinical result", "Clinical result flagged."),
    "retract": ("Retract finding", "Significant finding retracted."),
    "record": ("Record communication", "Communication recorded."),
    "correct": ("Correct communication", "Communication corrected."),
    "void": ("Void communication", "Communication voided."),
}
COMMUNICATION_FORMS = {"record", "correct"}


@contextmanager
def _reading(request):
    with one_reading(), timezone.override(laboratory_zone()):
        yield reading_account(request)


def _note(request, case):
    access.note(
        request, AccessKind.RECORD, target=Case(pk=case["pk"]), patient_id=case["patient_id"]
    )


def _present_entry(entry):
    clocks = (
        "recorded_at",
        "first_recorded_at",
        "first_received_at",
        "finding_time",
        "occurred_at",
    )
    return {
        **entry,
        "times": {key: call_time(entry[key]) for key in clocks if entry[key] is not None},
    }


def _show(request, case, *, action=None, **context):
    _note(request, case)
    title = ACTIONS[action][0] if action else TITLE
    here = reverse("reports:call_log", args=[case["pk"]])
    crumbs = [
        ("Cases", reverse("cases:list")),
        (case["number"], reverse("cases:detail", args=[case["pk"]])),
    ]
    if action:
        crumbs.append((TITLE, here))
    crumbs.append((title, None))
    return render(
        request,
        "reports/call_action.html" if action else "reports/call_log.html",
        {
            "case": case,
            "received_time": call_time(case["received_at"]),
            "page_title": title,
            "cancel_url": here,
            "crumbs": crumbs,
            "action": action,
            "destructive": action in ("retract", "void"),
            **context,
            **menu_reading(request, request.user),
        },
    )


@handles_patient_information
@require_GET
@transaction.non_atomic_requests
@login_required
def call_log(request, pk):
    try:
        with _reading(request) as reader:
            case, rows = call_history(reader, pk)
            entries = [_present_entry(row) for row in rows]
            findings = [
                row
                for row in entries
                if row["kind"] == CallKind.RAISED and row["replaced_by"] is None
            ]
            return _show(
                request, case, entries=entries, findings=findings, pathologist=can_take(reader)
            )
    except Case.DoesNotExist as exc:
        raise Http404 from exc


def _form(request, reader, review, action):
    data = request.POST if request.method == "POST" else None
    initial = {"seen": review.seen}
    if action == "flag":
        initial["result_id"] = whole_number(request.GET.get("result", ""))
    if action in COMMUNICATION_FORMS:
        form = CommunicationForm(data, reader=reader, review=review, initial=initial)
    elif action == "raise":
        form = FindingForm(data, initial=initial)
    elif action == "flag":
        form = ResultFlagForm(data, results=review.results, initial=initial)
    else:
        form = ChangeReasonForm(data, initial=initial)
    stale = False
    if data is not None:
        try:
            evidence = data.getlist("seen")
            check_seen(evidence[0] if len(evidence) == 1 else None, review.seen)
        except ValidationError:
            stale = True
            del form.fields["seen"]
            form.add_error(None, STALE)
        if not stale and any(len(data.getlist(field)) > 1 for field in form.fields):
            form.add_error(None, "Give one answer for each field.")
    return form, stale


def _review_page(request, review, action, form, stale):
    return _show(
        request,
        review.case,
        action=action,
        form=form,
        prior=_present_entry(review.prior) if review.prior else None,
        # Nothing to choose from leaves the form without its submission.
        blocked=(action in COMMUNICATION_FORMS and not review.has_recipients)
        or (action == "flag" and not review.results),
        communication=action in COMMUNICATION_FORMS,
        stale=stale,
    )


def _save(reader, case_id, entry_id, action, data):
    values = {"actor": reader, "case_id": case_id, "seen": data["seen"]}
    if action == "raise":
        return calls.raise_finding(**values, description=data["description"])
    if action == "flag":
        return calls.flag_result(**values, result_id=data["result_id"])
    if action == "retract":
        return calls.retract_finding(**values, finding_id=entry_id, reason=data["reason"])
    if action == "void":
        return calls.void_call(**values, supersedes_id=entry_id, reason=data["reason"])
    return calls.record_call(
        **values,
        finding_id=data["finding_id"],
        speaker_id=data["speaker_id"].pk,
        affiliation_id=data["affiliation_id"].pk if data["affiliation_id"] else None,
        contact_id=data["contact_id"].pk if data["contact_id"] else None,
        method=data["method"],
        occurred_at=data["occurred_at"],
        message=data["message"],
        read_back=data["read_back"],
        supersedes_id=entry_id,
        reason=data.get("reason", ""),
    )


def _errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _action(request, pk, entry_id, action):
    with _reading(request) as reader:
        review = call_review(reader, pk, action, entry_id)
        form, stale = _form(request, reader, review, action)
        if not form.is_valid():
            return _review_page(request, review, action, form, stale)
    try:
        _save(reader, pk, entry_id, action, form.cleaned_data)
    except ValidationError as exc:
        # The write may have waited on a lock. Draw from an authorized new reading, and
        # never retry a submission against evidence it did not carry.
        with _reading(request) as reader:
            review = call_review(reader, pk, action, entry_id)
            form, stale = _form(request, reader, review, action)
            if form.is_valid():
                _errors(form, exc)
            return _review_page(request, review, action, form, stale)
    _note(request, review.case)
    messages.success(request, ACTIONS[action][1])
    return redirect("reports:call_log", pk)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def call_action(request, pk, *, action, entry_id=None):
    try:
        return _action(request, pk, entry_id, action)
    except (Case.DoesNotExist, CallEntry.DoesNotExist) as exc:
        if request.method == "GET":
            raise Http404 from exc
        # The entry may have changed or the case may have been cancelled. The redirect
        # must never distinguish an entry from a different case from a missing entry.
        try:
            with _reading(request) as reader:
                case, _entries = call_history(reader, pk)
                _note(request, case)
        except Case.DoesNotExist as missing:
            raise Http404 from missing
        messages.warning(request, "This action is no longer available. Check the call log.")
        return redirect("reports:call_log", pk)
