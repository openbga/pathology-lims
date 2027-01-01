"""Portal orders for the staff who receive specimens: the list, one order, its requisition,
accessioning its case, and closing an order that will not be accessioned.

The list and the order's page show what was asked for and by whom, and never the patient. The
requisition and the accession page hold the patient's details: they need Can view patient
information, after Confirm it is you where the laboratory asks for it (core.reveal_confirmation).
Once a case is accessioned from the order, staff who may open the case download the requisition too.
Closing and reopening an order show no patient and need no more than the role.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from accounts.acting import holding
from cases.forms import quiet
from cases.models import case_label
from cases.views import accession_page
from catalog.views import _contention, _errors
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from .accession import NEEDS_VIEW, linked_case
from .closing import close_order, closings_of, find_replacement, reopen_order, with_state
from .forms import CloseForm, ReopenForm, StaffOrderFilter
from .models import MARKED, ClosingOutcome, PortalOrder
from .permissions import can_read, require_reader
from .portal_views import requisition_response

TITLE = "Portal orders"
COLUMNS = {
    "number": "pk",
    "client": ("client_name", "site_name"),
    "collected": "collected_on",
    "submitted": ("submitted_at", "pk"),
}


def _without_patient():
    return with_state(PortalOrder.objects.defer(*MARKED))


def _refine(orders, cleaned):
    match cleaned.get("case"):
        case "none":
            return orders.filter(case_pk__isnull=True, closing_pk__isnull=True)
        case "some":
            return orders.filter(case_pk__isnull=False)
        case "closed":
            return orders.filter(closing_pk__isnull=False)
    return orders


@login_required
@require_safe
def order_list(request):
    require_reader(request.user)
    return list_response(
        request,
        queryset=_without_patient(),
        columns=COLUMNS,
        default_sort="-submitted",
        form_class=StaffOrderFilter,
        search_fields=("number", "client_name", "site_name"),
        filter_fields={"client": "client"},
        refine=_refine,
        date_fields=(("submitted", "submitted_at"),),
        template="portal_orders/list.html",
        title=TITLE,
        inline=("client", "case"),
        more=("submitted_from", "submitted_to"),
        placeholder="Request number or organization",
    )


def _closing_history(closings):
    """Each closing and reopening of an order, oldest first."""
    entries = []
    for closing in closings:
        title = f"Closed: {closing.get_outcome_display()}"
        if closing.replacement is not None:
            title += f", {closing.replacement.number}"
        entries.append(
            {
                "title": title,
                "at": closing.closed_at,
                "actor": closing.closed_by,
                "reason": closing.reason,
            }
        )
        if hasattr(closing, "reopening"):
            entries.append(
                {
                    "title": "Reopened",
                    "at": closing.reopening.reopened_at,
                    "actor": closing.reopening.reopened_by,
                    "reason": closing.reopening.reason,
                }
            )
    return entries


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_safe
def order_detail(request, number):
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        order = _without_patient().filter(number=number).first()
        if order is None:
            raise Http404("No such order.")
        closings = closings_of(order)
        context = {
            "page_title": order.number,
            "crumbs": [(TITLE, reverse("portal_orders:list")), (order.number, None)],
            "order": order,
            "closing": closings[-1] if order.closing_pk is not None else None,
            "history": _closing_history(closings),
            "may_open_requisition": may_view(reader),
            **menu_reading(request, reader),
        }
        access.note(request, AccessKind.RECORD, target=order)
        return render(request, "portal_orders/detail.html", context)


@never_cache
@handles_patient_information
@login_required
@require_GET
def requisition(request, number):
    with transaction.atomic(), holding(request.user) as current:
        if current is None:
            raise Http404("No such order.")
        # An accessioned order's requisition is a file of its case, for whoever may open the case.
        case = linked_case(current, number) if current.client_id is None else None
        if not can_read(current) and case is None:
            raise PermissionDenied("Your role does not permit this action.")
        if not may_view(current):
            raise PermissionDenied("The requisition needs Can view patient information.")
        if not PortalOrder.objects.filter(number=number).exists():
            raise Http404("No such order.")
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        return requisition_response(
            request,
            PortalOrder.objects.get(number=number),
            patient_id=case[1] if case is not None else None,
        )


@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def accession(request, number):
    """The accessioning form, started from the order. Who may use it is decided before anything of
    the patient is read, and again by the service that saves the case."""
    detail = reverse("portal_orders:detail", args=[number])
    with transaction.atomic(), holding(request.user) as current:
        if current is None:
            raise Http404("No such order.")
        require_reader(current)
        if not may_view(current):
            raise PermissionDenied(NEEDS_VIEW)
        found = _without_patient().filter(number=number).first()
        if found is None:
            raise Http404("No such order.")
        # A form already open is answered by the service, with what was typed kept.
        if request.method == "GET" and found.case_pk is not None:
            label = case_label(found.case_number, found.case_demonstration)
            messages.info(request, f"{number} was already accessioned as case {label}.")
            return redirect(detail)
        if request.method == "GET" and found.closing_pk is not None:
            messages.info(request, f"{number} is closed. Reopen it to accession its case.")
            return redirect(detail)
        if request.method == "GET" and not found.client.is_active:
            messages.warning(
                request, f"{number} cannot be accessioned while {found.client} is deactivated."
            )
            return redirect(detail)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        order = PortalOrder.objects.select_related("client").get(number=number)
    return accession_page(
        request,
        order.client,
        action=reverse("portal_orders:accession", args=[number]),
        crumbs=[(TITLE, reverse("portal_orders:list")), (number, detail)],
        cancel_url=detail,
        order=order,
    )


REPLACED = ClosingOutcome.REPLACED
CHECK_REPLACEMENT = "Check the order shown below. If it is the right one, select Close order again."


def _save(form, call):
    """Whether `call` saved the change; its refusal is shown on the form."""
    try:
        call()
    except ValidationError as exc:
        _errors(form, exc)
    except DatabaseError as exc:
        _contention(form, exc)
    else:
        return True
    return False


def _found(number):
    order = _without_patient().filter(number=number).first()
    if order is None:
        raise Http404("No such order.")
    return order


def _draw(request, order, template, title, **context):
    """A closing page of `order`, inside its reading. It shows what the order asks for, so opening
    it is recorded like opening the order."""
    detail = reverse("portal_orders:detail", args=[order.number])
    access.note(request, AccessKind.RECORD, target=order)
    return render(
        request,
        template,
        {
            "page_title": title,
            "crumbs": [
                (TITLE, reverse("portal_orders:list")),
                (order.number, detail),
                (title, None),
            ],
            "cancel_url": detail,
            "order": order,
            **context,
        },
    )


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def close(request, number):
    """Close an order without a case. An order that replaces it is shown before anything is saved:
    the page sends back the number it showed (`shown`)."""
    require_reader(request.user)
    form = replacement = None
    if request.method == "POST":
        order = _found(number)
        data = request.POST.copy()
        form = CloseForm(data)
        only_show = "show_order" in data
        if only_show:
            quiet(form)
            wanted = True
        else:
            form.is_valid()
            typed, outcome = form.cleaned_data, form.cleaned_data.get("outcome")
            # Shown again, and not forgotten, when another field is refused, also the outcome.
            wanted = typed.get("replacement") if outcome is None else outcome == REPLACED
            wanted = wanted and "replacement" in typed
        if wanted:
            try:
                replacement = find_replacement(order, data.get("replacement"))
            except ValidationError as exc:
                _errors(form, exc)
        unseen = replacement is not None and data.get("shown") != replacement.number
        data["shown"] = replacement.number if replacement is not None else ""
        if unseen and not only_show:
            form.add_error("replacement", CHECK_REPLACEMENT)
        if not only_show and form.is_valid():
            values = {name: value for name, value in form.cleaned_data.items() if name != "shown"}
            if _save(form, lambda: close_order(actor=request.user, order_id=order.pk, **values)):
                messages.success(request, f"{number} closed.")
                return redirect("portal_orders:detail", number=number)
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        order = _found(number)
        if form is None:
            if order.case_pk is not None:
                label = case_label(order.case_number, order.case_demonstration)
                messages.info(request, f"{number} was accessioned as case {label}.")
                return redirect("portal_orders:detail", number=number)
            if order.closing_pk is not None:
                messages.info(request, f"{number} is already closed.")
                return redirect("portal_orders:detail", number=number)
            latest = order.closings.order_by("-pk").values_list("pk", flat=True).first()
            form = CloseForm(initial={"seen": latest})
        if replacement is not None:
            access.note(request, AccessKind.RECORD, target=replacement)
        return _draw(
            request,
            order,
            "portal_orders/close.html",
            "Close order",
            form=form,
            replacement=replacement,
            **menu_reading(request, reader),
        )


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def reopen(request, number):
    """Reopen a closed order, so that its case can be accessioned."""
    require_reader(request.user)
    form = None
    if request.method == "POST":
        order = _found(number)
        form = ReopenForm(request.POST)
        if form.is_valid() and _save(
            form,
            lambda: reopen_order(actor=request.user, order_id=order.pk, **form.cleaned_data),
        ):
            messages.success(request, f"{number} reopened.")
            return redirect("portal_orders:detail", number=number)
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        order = _found(number)
        closing = closings_of(order)[-1] if order.closing_pk is not None else None
        if form is None:
            if closing is None:
                messages.info(request, f"{number} is not closed.")
                return redirect("portal_orders:detail", number=number)
            form = ReopenForm(initial={"seen": closing.pk})
        return _draw(
            request,
            order,
            "portal_orders/reopen.html",
            "Reopen order",
            form=form,
            closing=closing,
            **menu_reading(request, reader),
        )
