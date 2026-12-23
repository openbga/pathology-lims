"""Portal orders for the staff who receive specimens: the list, one order and its requisition.

The list and the order's page show what was asked for and by whom, and never the patient. The
requisition holds the patient's details: it needs Can view patient information, after Confirm it is
you where the laboratory asks for it (core.reveal_confirmation).
"""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from accounts.acting import holding
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from .forms import StaffOrderFilter
from .models import MARKED, PortalOrder
from .permissions import require_reader
from .portal_views import requisition_response

TITLE = "Portal orders"
COLUMNS = {
    "number": "pk",
    "client": ("client_name", "site_name"),
    "collected": "collected_on",
    "submitted": ("submitted_at", "pk"),
}


def _without_patient():
    return PortalOrder.objects.defer(*MARKED)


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
        date_fields=(("submitted", "submitted_at"),),
        template="portal_orders/list.html",
        title=TITLE,
        inline=("client",),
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
        require_reader(current)
        if not may_view(current):
            raise PermissionDenied("The requisition needs Can view patient information.")
        if not PortalOrder.objects.filter(number=number).exists():
            raise Http404("No such order.")
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        return requisition_response(request, PortalOrder.objects.get(number=number))
