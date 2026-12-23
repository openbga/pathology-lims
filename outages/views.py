"""Outage receipts: the lists of paper receipts, one list with its receipts, one receipt, and the
forms that enter, match, correct and resolve them. Staff who accession cases read them; a
supervisor also resolves conflicts and closes a list (outages.permissions, checked again by
outages.services). A receipt's page names its case and organization and leaves an access record of
the case; the lists show case numbers only, as the work lists do. No page names a patient.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from cases.days import laboratory_zone
from cases.models import Case
from cases.views import accession_start
from catalog.views import _contention, _errors
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from custody.material import valid_id

from . import selectors, services
from .forms import (
    CloseForm,
    ConfirmForm,
    MatchForm,
    OutageCorrectForm,
    OutageFilter,
    OutageForm,
    ReceiptCorrectForm,
    ReceiptFilter,
    ReceiptForm,
    ReopenForm,
    WithoutCaseForm,
)
from .models import Outcome, PaperReceipt
from .permissions import can_resolve, require_reader, require_resolver

TITLE = "Outage receipts"
OUTAGE_COLUMNS = {
    "outage": "pk",
    "period": "started_at",
    "receipts": "receipt_count",
    "unresolved": "unresolved",
}
RECEIPT_COLUMNS = {"number": "number", "received": "received_at", "entered": "entered_at"}


def _crumbs(*tail):
    return [(TITLE, reverse("outages:list")), *tail]


def _outage_crumb(outage):
    return (str(outage), reverse("outages:outage", args=[outage.pk]))


def _receipt_title(receipt):
    return f"Paper receipt {receipt.number}"


def _refine_outages(rows, cleaned):
    if state := cleaned.get("state"):
        rows = rows.filter(closed_at__isnull=state == "open")
    return rows


@transaction.non_atomic_requests
@login_required
@require_GET
def outage_list(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.outages_of(reader),
            columns=OUTAGE_COLUMNS,
            default_sort="-period",
            form_class=OutageFilter,
            search_fields=("receipts__number",),
            refine=lambda rows, cleaned: _refine_outages(rows, cleaned).distinct(),
            template="outages/list.html",
            title=TITLE,
            placeholder="Temporary number",
            inline=("state",),
            extra=menu_reading(request, reader),
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def outage(request, pk):
    with one_reading():
        reader = reading_account(request)
        found = _outage(reader, pk)

        def refine(rows, cleaned):
            if status := cleaned.get("status"):
                rows = rows.filter(selectors.status_filter(status))
            return rows

        def present(rows):
            return [
                {"receipt": row, "status": label, "tone": tone}
                for row in rows
                for label, tone in (selectors.status_of(row),)
            ]

        return list_response(
            request,
            queryset=selectors.receipts_of(reader, pk),
            columns=RECEIPT_COLUMNS,
            default_sort="number",
            form_class=ReceiptFilter,
            search_fields=("number", "case__number"),
            refine=refine,
            present=present,
            template="outages/outage.html",
            title=str(found),
            placeholder="Temporary number or case number",
            inline=("status",),
            extra={
                "outage": found,
                "history": selectors.outage_history(found),
                "overlapping": [] if found.closed_at else selectors.overlapping(found),
                "can_resolve": can_resolve(reader),
                "crumbs": _crumbs((str(found), None)),
                **menu_reading(request, reader),
            },
        )


def _outage(reader, pk):
    require_reader(reader)
    found = (
        selectors.outages_of(reader).select_related("closed_by").filter(pk=pk).first()
        if valid_id(pk)
        else None
    )
    if found is None:
        raise Http404("No such outage.")
    return found


def _receipt_page(reader, pk):
    require_reader(reader)
    if not valid_id(pk):
        raise Http404("No such paper receipt.")
    try:
        return selectors.receipt_page(reader, pk)
    except PaperReceipt.DoesNotExist:
        raise Http404("No such paper receipt.") from None


def _save(form, call):
    """Whether `call` saved the valid form; its refusal is shown on the form."""
    try:
        call(form.cleaned_data)
    except ValidationError as exc:
        _errors(form, exc)
    except DatabaseError as exc:
        _contention(form, exc)
    else:
        return True
    return False


def _draw(request, form, title, *, crumbs, cancel_url, roles, **context):
    return render(
        request,
        "outages/form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "form": form,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": cancel_url,
            **context,
        },
    )


def _bind(request, form_class, revision, initial=None, **kwargs):
    """The posted form, or a new one that carries the record's revision."""
    if request.method == "POST":
        return form_class(request.POST, **kwargs)
    return form_class(initial={"expected_revision": revision, **(initial or {})}, **kwargs)


def _stale(form, revision):
    """Say on a refused form that the record changed since it was drawn."""
    shown = form.data.get("expected_revision")
    if form.is_bound and shown != str(revision) and services.CHANGED not in form.non_field_errors():
        form.add_error(None, services.CHANGED)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def outage_open(request):
    require_reader(request.user)
    form = OutageForm(request.POST if request.method == "POST" else None)
    if form.is_bound and form.is_valid():
        opened = []
        if _save(
            form,
            lambda data: opened.append(services.open_outage(actor=request.user, **data)),
        ):
            messages.success(request, f"{opened[0]} opened. Enter the receipts on its paper log.")
            return redirect("outages:outage", pk=opened[0].pk)
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        roles = menu_reading(request, reader)
    return _draw(
        request,
        form,
        "New outage list",
        crumbs=_crumbs(),
        cancel_url=reverse("outages:list"),
        roles=roles,
    )


def _outage_action(
    request, pk, title, *, require, form_class, call, done, closed=False, initial=None
):
    """An action form on one outage list: shown while the list is open (or `closed`)."""
    require(request.user)
    if request.method == "POST":
        form = form_class(request.POST)
        if form.is_valid() and _save(form, call):
            messages.success(request, done)
            return redirect("outages:outage", pk=pk)
    with one_reading():
        reader = reading_account(request)
        require(reader)
        found = _outage(reader, pk)
        roles = menu_reading(request, reader)
    blocked = ""
    if (found.closed_at is not None) != closed:
        blocked = services.IS_OPEN if closed else services.IS_CLOSED
    if request.method != "POST":
        form = _bind(request, form_class, found.revision, initial(found) if initial else None)
    else:
        _stale(form, found.revision)
    return _draw(
        request,
        form if form.is_bound or not blocked else None,
        title,
        crumbs=_crumbs(_outage_crumb(found)),
        cancel_url=reverse("outages:outage", args=[pk]),
        roles=roles,
        blocked=blocked,
        outage=found,
    )


def _local(moment):
    return timezone.localtime(moment, laboratory_zone())


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def outage_correct(request, pk):
    return _outage_action(
        request,
        pk,
        "Correct period",
        require=require_reader,
        form_class=OutageCorrectForm,
        call=lambda data: services.correct_outage(actor=request.user, outage_id=pk, **data),
        done="Paper log period corrected.",
        initial=lambda found: {
            "started_at": _local(found.started_at),
            "ended_at": _local(found.ended_at),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def outage_close(request, pk):
    return _outage_action(
        request,
        pk,
        "Close list",
        require=require_resolver,
        form_class=CloseForm,
        call=lambda data: services.close_outage(actor=request.user, outage_id=pk, **data),
        done="List closed. It agrees with the paper log.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def outage_reopen(request, pk):
    return _outage_action(
        request,
        pk,
        "Reopen list",
        require=require_resolver,
        form_class=ReopenForm,
        call=lambda data: services.reopen_outage(actor=request.user, outage_id=pk, **data),
        done="List reopened.",
        closed=True,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def receipt_enter(request, pk):
    require_reader(request.user)
    form = ReceiptForm(request.POST if request.method == "POST" else None)
    repeated = None
    if form.is_bound and form.is_valid():
        try:
            saved = services.enter_receipt(
                actor=request.user,
                outage_id=pk,
                case_number=form.cleaned_data["case_number"],
                **form.details(),
            )
        except services.Repeated as exc:
            repeated = exc.receipt.pk
            _errors(form, exc)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(
                request, f"{_receipt_title(saved)} entered: {services.match_label(saved)}."
            )
            return redirect("outages:outage", pk=pk)
    with one_reading():
        reader = reading_account(request)
        found = _outage(reader, pk)
        earlier = selectors.receipt_page(reader, repeated) if repeated else None
        roles = menu_reading(request, reader)
    blocked = services.IS_CLOSED if found.closed_at is not None else ""
    return _draw(
        request,
        form if form.is_bound or not blocked else None,
        "Enter receipt",
        crumbs=_crumbs(_outage_crumb(found)),
        cancel_url=reverse("outages:outage", args=[pk]),
        roles=roles,
        blocked=blocked,
        outage=found,
        earlier=earlier,
    )


def _note(request, page):
    case = page.receipt.case
    if case is not None:
        access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_id)


@transaction.non_atomic_requests
@login_required
@require_GET
def receipt(request, pk):
    with one_reading():
        reader = reading_account(request)
        page = _receipt_page(reader, pk)
        roles = menu_reading(request, reader)
    _note(request, page)
    title = _receipt_title(page.receipt)
    return render(
        request,
        "outages/receipt.html",
        {
            **roles,
            "page_title": title,
            "page": page,
            "receipt": page.receipt,
            "outage": page.outage,
            "crumbs": _crumbs(_outage_crumb(page.outage), (title, None)),
        },
    )


def _receipt_action(request, pk, title, *, require, build, call, done, unavailable=None):
    """An action form on one receipt of an open list. `build(page)` gives the form's class, first
    values and arguments; `unavailable(page)` says why the action does not apply, if it does not.
    `title` may depend on the page."""
    require(request.user)
    with one_reading():
        reader = reading_account(request)
        require(reader)
        page = _receipt_page(reader, pk)
        roles = menu_reading(request, reader)
    title = title(page) if callable(title) else title
    form_class, initial, kwargs = build(page)
    form = _bind(request, form_class, page.receipt.revision, initial, **kwargs)
    blocked = "" if page.can_change else services.IS_CLOSED
    if not blocked and unavailable is not None:
        blocked = unavailable(page)
    if form.is_bound:
        if form.is_valid() and _save(form, call):
            messages.success(request, done)
            return redirect("outages:receipt", pk=pk)
        _stale(form, page.receipt.revision)
    _note(request, page)
    return _draw(
        request,
        form if form.is_bound or not blocked else None,
        title,
        crumbs=_crumbs(
            _outage_crumb(page.outage),
            (_receipt_title(page.receipt), reverse("outages:receipt", args=[pk])),
        ),
        cancel_url=reverse("outages:receipt", args=[pk]),
        roles=roles,
        blocked=blocked,
        outage=page.outage,
        page=page,
        receipt=page.receipt,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def receipt_correct(request, pk):
    def build(page):
        row = page.receipt
        initial = {
            "number": row.number,
            "received_by": row.received_by_id,
            "received_at": _local(row.received_at),
        }
        return ReceiptCorrectForm, initial, {"receiver_id": row.received_by_id}

    def call(data):
        services.correct_receipt(
            actor=request.user,
            receipt_id=pk,
            **{**data, "received_by": data["received_by"].pk},
        )

    return _receipt_action(
        request,
        pk,
        "Correct details",
        require=require_reader,
        build=build,
        call=call,
        done="Paper receipt corrected.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def receipt_match(request, pk):
    def build(page):
        first = page.receipt.outcome == Outcome.UNMATCHED
        initial = {"case_number": page.receipt.case.number if page.receipt.case else ""}
        return MatchForm, initial, {"first": first}

    return _receipt_action(
        request,
        pk,
        lambda page: (
            "Match to a case" if page.receipt.outcome == Outcome.UNMATCHED else "Correct match"
        ),
        require=require_reader,
        build=build,
        call=lambda data: services.match_receipt(actor=request.user, receipt_id=pk, **data),
        done="Paper receipt saved.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def receipt_confirm(request, pk):
    def call(data):
        services.confirm_match(
            actor=request.user,
            receipt_id=pk,
            expected_revision=data["expected_revision"],
            conflicts=data["conflicts"].split(","),
            reason=data["reason"],
        )

    return _receipt_action(
        request,
        pk,
        "Confirm match",
        require=require_resolver,
        build=lambda page: (
            ConfirmForm,
            {"conflicts": ",".join(selectors.evidence_of(page.receipt, page.conflicts))},
            {},
        ),
        call=call,
        done="Match confirmed.",
        unavailable=lambda page: "" if page.conflicts else services.NOT_CONFLICTING,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def receipt_without_case(request, pk):
    return _receipt_action(
        request,
        pk,
        "Record without a case",
        require=require_resolver,
        build=lambda page: (WithoutCaseForm, None, {}),
        call=lambda data: services.record_without_case(actor=request.user, receipt_id=pk, **data),
        done="Paper receipt recorded without a case.",
    )


@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def receipt_accession(request, pk):
    """The two steps of accessioning, for an unmatched receipt. A form already open is answered by
    the service when the receipt was matched meanwhile, with what was typed kept."""
    require_reader(request.user)
    page = _receipt_page(request.user, pk)
    row, detail = page.receipt, reverse("outages:receipt", args=[pk])
    if request.method == "GET" and (not page.can_change or row.outcome != Outcome.UNMATCHED):
        why = services.match_label(row) if page.can_change else "on a closed list"
        messages.info(request, f"{_receipt_title(row)} is {why}.")
        return redirect(detail)
    return accession_start(
        request,
        address=reverse("outages:receipt-accession", args=[pk]),
        crumbs=_crumbs(_outage_crumb(page.outage), (_receipt_title(row), detail)),
        cancel_url=detail,
        receipt=row,
    )
