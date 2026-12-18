"""Staff inventory and reviewed changes to outside material returns."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_role
from cases.models import Case, case_label
from cases.permissions import can_accession, require_accessioner
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from custody import selectors as custody
from custody.permissions import can_handover, require_handover

from . import return_evidence as evidence
from . import return_selectors as read
from . import returns
from .return_forms import CorrectForm, RecordForm, SelectForm, VoidForm
from .return_models import ReturnAction

INVENTORY = "consultation_returns:inventory"
TITLE = "Outside material returns"
SELECT = "Record outside material return"
REVIEW = "Review outside material return"
NO_DESTINATIONS = "Add or reactivate an outside location before recording a return."


def _options(reader, pk):
    try:
        return read.options(reader, pk)
    except Case.DoesNotExist:
        raise Http404 from None


def _review(reader, pk, **selection):
    try:
        return read.review(reader, pk, **selection)
    except Case.DoesNotExist:
        raise Http404 from None


def _context(request, reader, page, title, *, kind=AccessKind.RECORD):
    pk = page.case_id
    case_url = reverse("cases:detail", args=[pk]) + "#outside-consultation-heading"
    inventory_url = reverse(INVENTORY, args=[pk])
    crumbs = [
        ("Cases", reverse("cases:list")),
        (case_label(page.number, page.is_demonstration), case_url),
    ]
    if title != TITLE:
        crumbs.append((TITLE, inventory_url))
    crumbs.append((title, None))
    access.note(request, kind, target=Case(pk=pk), patient_id=page.patient_id)
    return {
        **menu_reading(request, reader),
        "page": page,
        "page_title": title,
        "crumbs": crumbs,
        "inventory_url": inventory_url,
        "select_url": reverse("consultation_returns:select", args=[pk]),
        "review_url": reverse("consultation_returns:review", args=[pk]),
    }


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _same_reading(reader, action, pk, token, current, *, batch_id=None):
    if not current:
        return False
    try:
        original = evidence.read(reader, action, pk, token, batch_id=batch_id)
        latest = evidence.read(reader, action, pk, current, batch_id=batch_id)
    except ValidationError:
        return False
    return (original.reading, original.handler_id) == (latest.reading, latest.handler_id)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_safe
def inventory(request, pk):
    with one_reading():
        reader = reading_account(request)
        page = _options(reader, pk)
        context = _context(request, reader, page, TITLE, kind=AccessKind.HISTORY)
        handles = {
            kind for kind in {item.kind for item in page.items} if can_handover(reader, kind)
        }
        custody_rows = {
            (row.item.kind, row.item.pk): row for row in custody.case_panel(reader, Case(pk=pk))
        }
        context.update(
            items=[(item, custody_rows[item.kind, item.item_id]) for item in page.items],
            may_select=can_accession(reader) and bool(handles),
            no_destinations=NO_DESTINATIONS if page.actionable and not page.locations else "",
        )
        return render(request, "consultations/returns/inventory.html", context)


def _selection(request, reader, page, *, form=None, stale=False):
    return render(
        request,
        "consultations/returns/select.html",
        {
            **_context(request, reader, page, SELECT),
            "form": form or SelectForm(options=page, initial={"token": page.token}),
            "blocked": evidence.CHANGED if stale else "",
            "no_destinations": NO_DESTINATIONS if page.actionable and not page.locations else "",
        },
    )


@transaction.non_atomic_requests
@never_cache
@login_required
@require_safe
def select(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        return _selection(request, reader, _options(reader, pk))


def _confirmation(request, reader, page, form, reviewed=None, *, blocked=""):
    return render(
        request,
        "consultations/returns/review.html",
        {
            **_context(request, reader, page, REVIEW),
            "form": form,
            "reviewed": reviewed,
            "blocked": blocked,
        },
    )


@sensitive_variables()
def _record(request, pk):
    require_accessioner(request.user)
    form = RecordForm(request.POST)
    problem = None
    if form.is_valid():
        try:
            returns.record(actor=request.user, case_id=pk, **form.submission())
        except Case.DoesNotExist:
            raise Http404 from None
        except ValidationError as error:
            problem = error
        else:
            messages.success(request, "Outside material return recorded.")
            return redirect(INVENTORY, pk=pk)

    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        page = _options(reader, pk)
        data = form.cleaned_data
        if {"token", "selection_token", "line_ids", "location_revision_id"} <= data.keys():
            try:
                reviewed = _review(
                    reader,
                    pk,
                    token=data["selection_token"],
                    line_ids=data["line_ids"],
                    location_revision_id=data["location_revision_id"],
                )
            except ValidationError:
                pass
            else:
                if _same_reading(reader, ReturnAction.RETURNED, pk, data["token"], reviewed.token):
                    if problem:
                        _errors(form, problem)
                    return _confirmation(request, reader, page, form, reviewed)
        return _confirmation(request, reader, page, form, blocked=evidence.CHANGED)


@transaction.non_atomic_requests
@never_cache
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def review(request, pk):
    if request.method == "POST" and "selection_token" in request.POST:
        return _record(request, pk)

    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        page = _options(reader, pk)
        if request.method != "POST":
            return _selection(request, reader, page)
        form = SelectForm(request.POST, options=page)
        if not _same_reading(reader, "select", pk, request.POST.get("token"), page.token):
            return _selection(request, reader, page, form=form, stale=True)
        if form.is_valid():
            data = form.cleaned_data
            try:
                reviewed = _review(reader, pk, **data)
            except ValidationError as error:
                _errors(form, error)
            else:
                return _confirmation(
                    request,
                    reader,
                    page,
                    RecordForm(
                        initial={**data, "selection_token": data["token"], "token": reviewed.token}
                    ),
                    reviewed,
                )
        return _selection(request, reader, page, form=form)


@transaction.non_atomic_requests
@never_cache
@sensitive_post_parameters()
@sensitive_variables()
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def change(request, pk, batch_id, *, void=False):
    action = ReturnAction.VOIDED if void else ReturnAction.CORRECTED
    title = "Void mistaken return" if void else "Correct return details"
    form_type = VoidForm if void else CorrectForm
    problem = form = None
    if request.method == "POST":
        require_accessioner(request.user)
        if void:
            require_role(request.user, "supervisor")
        form = form_type(request.POST)
        if form.is_valid():
            try:
                service = returns.void if void else returns.correct
                service(actor=request.user, case_id=pk, batch_id=batch_id, **form.cleaned_data)
            except Case.DoesNotExist:
                raise Http404 from None
            except ValidationError as error:
                problem = error
            else:
                messages.success(
                    request, "Mistaken return voided." if void else "Return details corrected."
                )
                return redirect(INVENTORY, pk=pk)

    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        if void:
            require_role(reader, "supervisor")
        page = _options(reader, pk)
        batch = next((row for row in page.batches if row.pk == batch_id), None)
        if batch is None:
            raise Http404
        for material_kind in {item.kind for item in batch.items}:
            require_handover(reader, material_kind)
        token = batch.void_token if void else batch.correct_token
        blocked = batch.void_unavailable if void else ""
        if batch.voided:
            blocked = "This return has already been voided."
        elif not token and not blocked:
            blocked = "The recorded custody has changed. Review the return and its custody history."
        if form is None:
            form = form_type(
                initial={
                    "token": token,
                    "returned_on": batch.current.returned_on,
                    "carrier": batch.current.carrier,
                }
            )
        elif not blocked and not _same_reading(
            reader, action, pk, request.POST.get("token"), token, batch_id=batch_id
        ):
            blocked = evidence.CHANGED
        elif problem:
            _errors(form, problem)
        return render(
            request,
            "consultations/returns/change.html",
            {
                **_context(request, reader, page, title),
                "batch": batch,
                "form": form,
                "blocked": blocked,
                "void": void,
                "submit_label": "Void return" if void else "Save correction",
            },
        )
