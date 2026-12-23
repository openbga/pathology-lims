"""Portal orders for the staff who receive specimens: the list, one order, its requisition and
accessioning its case.

The list and the order's page show what was asked for and by whom, and never the patient. The
requisition and the accession page hold the patient's details: they need Can view patient
information, after Confirm it is you where the laboratory asks for it (core.reveal_confirmation).
Once a case is accessioned from the order, staff who may open the case download the requisition too.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from accounts.acting import holding
from cases.models import case_label
from cases.views import accession_page
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from .accession import NEEDS_VIEW, linked_case, with_case
from .forms import StaffOrderFilter
from .models import MARKED, PortalOrder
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
    return with_case(PortalOrder.objects.defer(*MARKED))


def _refine(orders, cleaned):
    if cleaned.get("case"):
        return orders.filter(case_pk__isnull=cleaned["case"] == "none")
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
        context = {
            "page_title": order.number,
            "crumbs": [(TITLE, reverse("portal_orders:list")), (order.number, None)],
            "order": order,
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
