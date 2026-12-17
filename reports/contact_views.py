"""Accessioning staff can read and append private client contacts on an amendment."""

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
from cases.permissions import require_accessioner
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from requisitions.selectors import available_contacts

from . import contacts
from .contact_forms import ContactForm
from .contact_selectors import STALE, check_seen, contact_history, contact_review
from .delivery_forms import ReasonForm
from .models import AmendmentContact, ReportVersion

TITLE = "Amendment contacts"
ACTIONS = {
    "record": ("Record client contact", "Client contact recorded."),
    "correct": ("Correct client contact", "Client contact corrected."),
    "void": ("Void client contact", "Client contact voided."),
}


@contextmanager
def _reading(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        require_accessioner(reader)
        try:
            yield reader
        except ReportVersion.DoesNotExist as exc:
            raise Http404 from exc


def _show(request, version, *, action=None, **context):
    for target in (Case(pk=version["case_id"]), ReportVersion(pk=version["pk"])):
        access.note(request, AccessKind.RECORD, target=target, patient_id=version["patient_id"])
    title = ACTIONS[action][0] if action else TITLE
    here = reverse("reports:amendment_contacts", args=[version["number"]])
    crumbs = [("Amended reports", reverse("reports:amended_reports"))]
    if action:
        crumbs.append((version["number"], here))
    crumbs.append((title, None))
    return render(
        request,
        "reports/contact_action.html" if action else "reports/amendment_contacts.html",
        {
            "version": version,
            "page_title": title,
            "cancel_url": here,
            "crumbs": crumbs,
            "void": action == "void",
            **context,
            **menu_reading(request, request.user),
        },
    )


@handles_patient_information
@require_GET
@transaction.non_atomic_requests
@login_required
def amendment_contacts(request, number):
    with _reading(request) as reader:
        version, history = contact_history(reader, number)
        current = [row for row in history if not row["voided"] and not row["replaced_by"]]
        return _show(
            request,
            version,
            current=current,
            history=history,
            has_recipients=available_contacts(reader, version["case_id"]).exists(),
        )


def _save(reader, number, entry_id, action, data):
    values = {
        "actor": reader,
        "number": number,
        "supersedes_id": entry_id,
        "seen": data["seen"],
        "reason": data.get("reason", ""),
    }
    if action == "void":
        return contacts.void_contact(**values)
    return contacts.record_contact(
        **values,
        sender_id=data["sender_id"].pk,
        recipient_id=data["recipient_id"].pk,
        method=data["method"],
        occurred_at=data["occurred_at"],
    )


def _submission(request, reader, number, entry_id, action):
    review = contact_review(reader, number, entry_id, void=action == "void")
    data = request.POST.copy() if request.method == "POST" else None
    stale = False
    if data is not None:
        try:
            if len(data.getlist("seen")) != 1:
                raise ValidationError(STALE)
            check_seen(data.get("seen"), review.seen)
        except ValidationError:
            stale = True
    initial = {"seen": review.seen}
    if action == "void":
        form = ReasonForm(data, initial=initial)
    else:
        form = ContactForm(data, reader=reader, review=review, initial=initial)
    if stale:
        del form.fields["seen"]
        form.add_error(None, STALE)
    elif data is not None and any(len(data.getlist(key)) > 1 for key in form.fields):
        form.add_error(None, "Give one answer for each field.")
    return {
        "version": review.version,
        "action": action,
        "form": form,
        "prior": review.prior,
        "has_recipients": review.has_recipients,
        "stale": stale,
    }


def _action(request, number, entry_id, action):
    with _reading(request) as reader:
        context = _submission(request, reader, number, entry_id, action)
        form = context["form"]
        if not form.is_valid():
            return _show(request, **context)
    try:
        _save(reader, number, entry_id, action, form.cleaned_data)
    except ValidationError as refusal:
        # A write may have waited on an account, contact or case. Authorize
        # the form again and never retry the submission against a new reading.
        with _reading(request) as reader:
            context = _submission(request, reader, number, entry_id, action)
            form = context["form"]
            if form.is_valid():
                if hasattr(refusal, "error_dict"):
                    for name, errors in refusal.message_dict.items():
                        form.add_error(name if name in form.fields else None, errors)
                else:
                    form.add_error(None, refusal)
            return _show(request, **context)
    messages.success(request, ACTIONS[action][1])
    return redirect("reports:amendment_contacts", number)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def contact_action(request, number, *, action, entry_id=None):
    if action != "record":
        entry_id = whole_number(entry_id)
        if not entry_id:
            raise Http404
    try:
        return _action(request, number, entry_id, action)
    except AmendmentContact.DoesNotExist as exc:
        if request.method != "POST":
            raise Http404 from exc
        messages.warning(request, "This contact is no longer current. Check the history.")
        return redirect("reports:amendment_contacts", number)
