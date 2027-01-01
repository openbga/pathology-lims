"""Staff pages for additional recipients and observations of print and fax delivery.

Draw each page in one reading, including the form's directory options. A write runs
outside that reading so the service can recheck the evidence under its own locks.
"""

from contextlib import contextmanager
from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from cases.days import laboratory_zone
from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import case_facts
from cases.status import is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information

from . import delivery as actions
from . import delivery_selectors as read
from .delivery_forms import ChooseCopyForm, ConfirmCopyForm, DeliveryForm, ReasonForm
from .models import DeliveryMethod, ReportVersion
from .opening import opening_of
from .selectors import case_versions, version_facts


@contextmanager
def _reading(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        require_accessioner(reader)
        try:
            yield reader
        except ObjectDoesNotExist as exc:
            raise Http404 from exc


def _case_page(reader, pk):
    case = case_facts(reader, pk, clinical=True)
    if case is None:
        raise Http404
    return {
        "case": case,
        "page_title": "Copy recipients",
        "crumbs": [
            ("Cases", reverse("cases:list")),
            (case.number, reverse("cases:detail", args=[pk])),
        ],
        "cancel_url": reverse("reports:copies", args=[pk]),
    }


def _version_page(reader, number):
    version = version_facts(reader, number).restricted()
    return {
        "version": version,
        "page_title": "Report delivery",
        "crumbs": [
            ("Cases", reverse("cases:list")),
            (version.case_number, reverse("cases:detail", args=[version.case_pk])),
            (version.number, reverse("reports:version", args=[number])),
        ],
        "cancel_url": reverse("reports:delivery", args=[number]),
    }


def _show(request, template, context):
    form = context.get("form")
    if form is not None and form.errors and "confirm_endpoint" in form.fields:
        # Corrections to a refused submission need their own explicit confirmation.
        form.data.pop("confirm_endpoint", None)
    if "case" in context:
        case = context["case"]
        access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_pk)
    else:
        access.note(request, AccessKind.RECORD, target=ReportVersion(pk=context["version"].pk))
    context["crumbs"].append((context["page_title"], None))
    return render(request, template, context | menu_reading(request, request.user))


def _copy_history(rows):
    events = []
    for row in rows:
        events.append((row.added_at, "Copy recipient added", row.added_by, row.party, ""))
        if row.withdrawn_at:
            events.append(
                (
                    row.withdrawn_at,
                    "Copy recipient withdrawn",
                    row.withdrawn_by,
                    row.party,
                    row.reason,
                )
            )
    return sorted(events, key=lambda event: event[0])


@handles_patient_information
@require_GET
@transaction.non_atomic_requests
@login_required
def copies(request, pk):
    with _reading(request) as reader:
        context = _case_page(reader, pk)
        rows = read.copy_recipients(reader, pk)
        current = [row for row in rows if row.withdrawn_at is None]
        closed = is_closed(context["case"].status)
        context.update(
            recipients=current,
            history=_copy_history(rows),
            closed=closed,
            invalid=not closed and any(not row.valid for row in current),
            versions=case_versions(reader, pk) if closed else [],
        )
        return _show(request, "reports/copies.html", context)


@handles_patient_information
@require_GET
@transaction.non_atomic_requests
@login_required
def delivery(request, number):
    with _reading(request) as reader:
        context = _version_page(reader, number)
        rows = read.delivery_destinations(reader, context["version"].pk)
        context["opening"] = opening_of(context["version"].pk)
        history = [(entry, row.party) for row in rows for entry in row.history]
        context.update(
            destinations=rows,
            pending=sum(row.pending for row in rows),
            history=sorted(history, key=lambda item: item[0].pk),
        )
        return _show(request, "reports/delivery.html", context)


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, messages_for_field in error.message_dict.items():
            form.add_error(name if name in form.fields else None, messages_for_field)
    else:
        form.add_error(None, error)


def _reviewed(request, form_class, review, *, initial=None, **kwargs):
    """A redraw after a change asks for fresh confirmation against the new facts.
    Never turn an old submission into a write against the current reading."""
    if request.method == "GET":
        return form_class(initial={"seen": review.seen}, **kwargs)
    if initial is not None and "seen" not in request.POST:
        return form_class(initial=initial | {"seen": review.seen}, **kwargs)
    data = request.POST.copy()
    try:
        read.check_seen(data.get("seen"), review.seen)
    except ValidationError as error:
        data["seen"] = review.seen
        data.pop("confirm_portal", None)
        data.pop("confirm_endpoint", None)
        form = form_class(data, **kwargs)
        form.add_error(None, error)
        return form
    return form_class(data, **kwargs)


def _action(request, draw, save, success):
    """Only a valid, reviewed form gets as far as the write. On refusal read the
    record and authorize the form anew before returning any part of it."""
    template = "reports/delivery_action.html"
    with _reading(request) as reader:
        context = draw(request, reader)
        form = context["form"]
        if form is None or not form.is_valid() or "seen" not in form.fields:
            return _show(request, template, context)
    try:
        save(reader, context, form.cleaned_data)
    except ValidationError as error:
        with _reading(request) as reader:
            context = draw(request, reader)
            form = context["form"]
            if form is not None and form.is_valid():
                _errors(form, error)
            return _show(request, template, context)
    messages.success(request, success)
    return redirect(context["cancel_url"])


def _case_action(reader, pk, title):
    context = _case_page(reader, pk)
    context["crumbs"].append((context["page_title"], context["cancel_url"]))
    context["page_title"] = title
    return context


def _add_form(request, reader, *, pk):
    context = _case_action(reader, pk, "Add copy recipient")
    if is_closed(context["case"].status):
        raise Http404
    # A changed patient is a different disclosure decision. An ordinary field error keeps
    # the original evidence, but never reissue it automatically against another case reading.
    expected = read.chooser_seen(reader, pk)
    revision = request.GET.get("revision")
    try:
        if request.method == "POST":
            read.check_seen(request.POST.get("case_seen"), expected)
    except ValidationError:
        return context | {"form": None, "case_changed": True}
    if revision is not None and revision != str(context["case"].revision):
        return context | {"form": None, "case_changed": True}
    form = ChooseCopyForm(
        request.POST if request.method == "POST" else None,
        initial={"case_seen": expected},
        reader=reader,
    )
    context.update(form=form, submit_label="Review recipient")
    if form.is_valid():
        link = form.cleaned_data["affiliation_id"]
        method = form.cleaned_data["method"]
        try:
            review = read.copy_review(reader, pk, link.pk, method)
        except ValidationError as error:
            _errors(form, error)
        else:
            context.update(
                party=review.party,
                not_required=method != DeliveryMethod.PORTAL,
                submit_label="Add copy recipient",
                form=_reviewed(
                    request,
                    ConfirmCopyForm,
                    review,
                    initial={"case_seen": expected, "affiliation_id": link.pk, "method": method},
                    portal=method == DeliveryMethod.PORTAL,
                ),
            )
    return context


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def copy_add(request, pk):
    def save(reader, context, data):
        actions.add_copy(
            actor=reader,
            case_id=pk,
            affiliation_id=data["affiliation_id"],
            method=data["method"],
            seen=data["seen"],
            confirm_portal=data.get("confirm_portal", False),
        )

    return _action(request, partial(_add_form, pk=pk), save, "Copy recipient added.")


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def copy_withdraw(request, pk, recipient_id):
    def draw(request, reader):
        context = _case_action(reader, pk, "Withdraw copy recipient")
        review = read.withdrawal_review(reader, pk, recipient_id)
        context.update(
            party=review.party,
            destructive=True,
            form=_reviewed(request, ReasonForm, review),
        )
        return context

    def save(reader, context, data):
        actions.withdraw_copy(actor=reader, case_id=pk, recipient_id=recipient_id, **data)

    return _action(request, draw, save, "Copy recipient withdrawn.")


def _manual(request, number, destination_id, *, void):
    destination_id = whole_number(destination_id)

    def draw(request, reader):
        context = _version_page(reader, number)
        review = read.manual_review(reader, context["version"].pk, destination_id)
        row = review.destination
        if void and row.pending:
            raise Http404
        context["crumbs"].append((context["page_title"], context["cancel_url"]))
        if void:
            form = _reviewed(request, ReasonForm, review)
            title = "Void delivery"
        else:
            form = _reviewed(request, DeliveryForm, review, reader=reader, destination=row)
            title = "Record delivery" if row.pending else "Correct delivery"
        context.update(
            page_title=title,
            destination=row,
            party=row.party,
            destructive=void,
            form=form,
        )
        return context

    def save(reader, context, data):
        latest = context["destination"].latest
        values = {
            "actor": reader,
            "version_id": context["version"].pk,
            "destination_id": destination_id,
            "supersedes_id": latest.pk if latest else None,
            "seen": data["seen"],
            "reason": data.get("reason", ""),
        }
        if void:
            actions.void_delivery(**values)
        else:
            sender = data["sender_id"]
            actions.record_delivery(
                **values,
                sender_id=sender.pk if sender else None,
                sent_at=data["sent_at"],
                endpoint=data["endpoint"],
                confirm_endpoint=data["confirm_endpoint"],
            )

    return _action(request, draw, save, "Delivery voided." if void else "Delivery recorded.")


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def delivery_record(request, number, destination_id):
    return _manual(request, number, destination_id, void=False)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def delivery_void(request, number, destination_id):
    return _manual(request, number, destination_id, void=True)
