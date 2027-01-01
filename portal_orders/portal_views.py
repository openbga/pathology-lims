"""The portal's Orders pages: the list, a new order, one order and its requisition.

Every page works out the account's right to order again (portal_orders.rights) in its own reading,
and an order outside it is a 404. Searches travel by POST only. Each name listed, order opened and
requisition downloaded is an access record of the client account (core.access). An order the
laboratory closed says Withdrawn or Replaced and when, never why, and has no requisition.
"""

import logging

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from attachments.downloads import file_response
from cases.forms import quiet, quiet_formset
from clients.portal import client_read, client_required
from clients.portal_cases import portal_cases
from core import access
from core.grids import GridRequest
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.pdf import RenderError
from core.preferences import shown_private_grid

from .closing import with_state
from .forms import PORTAL_COLUMNS, SPECIMENS_PREFIX, OrderForm, PortalOrderFilter, Specimens
from .models import MAX_SPECIMENS, ClosingOutcome, PortalOrder
from .requisition import render_pdf
from .rights import ordering_right, orders_for
from .services import NO_RIGHT, SpecimenError, submit_order

logger = logging.getLogger(__name__)


@sensitive_variables()
def _searched(rows, search):
    if not search:
        return rows
    name = Q()
    for word in search.replace(",", " ").split():
        name &= Q(family_name__icontains=word) | Q(given_names__icontains=word)
    match = Q(number__iexact=search) | Q(submitter_reference__iexact=search)
    return rows.filter(match | name if name else match)


@never_cache
@handles_patient_information
@client_read
@require_http_methods(["GET", "HEAD", "POST"])
def orders(request):
    if set(request.GET) - {"sort", "per_page"}:
        return redirect("portal:orders")  # never carry a name typed into the address
    right = ordering_right(request.user)
    form = PortalOrderFilter(request.POST if request.method == "POST" else request.GET)
    page, chips, query = None, [], ""
    if right is not None and form.is_valid():
        grid = GridRequest.parse(form.cleaned_data, PORTAL_COLUMNS, "-submitted")
        shown_private_grid(request, grid)
        rows = with_state(_searched(orders_for(right), grid.query))
        page = grid.page(rows, PORTAL_COLUMNS)
        for order in page:
            access.note(request, AccessKind.REVEALED, target=order)
        if grid.query:
            chips.append(
                {"name": "q", "label": "Search", "value": "Applied", "remove_url": request.path}
            )
            # Keep a search that found something for paging and sorting; never echo another.
            query = grid.query if page else ""
    size = form.cleaned_data.get("per_page") if form.is_valid() else None
    return render(
        request,
        "portal_orders/portal_list.html",
        {
            "page_title": "Orders",
            "right": right,
            "page_obj": page,
            "sort": form.cleaned_data.get("sort", "-submitted") if form.is_valid() else "",
            "hidden": [form["per_page"].as_hidden()] if size and not page else [],
            "q": query,
            "filter_form": {"errors": form.errors},
            "search_limit": form.fields["q"].max_length,
            "active_filters": chips,
        },
    )


def _errors(form, exc):
    """The service's refusals on the form's fields; what names no field stands above the form."""
    for name, problems in (
        exc.message_dict if hasattr(exc, "error_dict") else {None: exc.messages}
    ).items():
        for problem in problems:
            form.add_error(name if name in form.fields else None, problem)


@never_cache
@handles_patient_information
@client_required
@require_http_methods(["GET", "POST"])
def order_new(request):
    right = ordering_right(request.user)
    if right is None:
        raise PermissionDenied(NO_RIGHT)
    if request.method == "POST" and "add_specimen" in request.POST:
        data = request.POST.copy()
        total = Specimens(data, prefix=SPECIMENS_PREFIX).total_form_count()
        grows = 0 <= total < MAX_SPECIMENS
        if grows:
            data[f"{SPECIMENS_PREFIX}-TOTAL_FORMS"] = str(total + 1)
            data[f"{SPECIMENS_PREFIX}-{total}-containers"] = "1"
        form = quiet(OrderForm(data, right=right))
        formset = quiet_formset(Specimens(data, prefix=SPECIMENS_PREFIX))
        if grows:
            formset.forms[total].fields["source"].widget.attrs["autofocus"] = True
    elif request.method == "POST":
        form = OrderForm(request.POST, right=right)
        formset = Specimens(request.POST, prefix=SPECIMENS_PREFIX)
        if form.is_valid() & formset.is_valid():
            try:
                order, created = submit_order(
                    actor=request.user, specimens=formset.rows(), **form.details()
                )
            except SpecimenError as exc:
                _errors(formset.forms[exc.index], exc.error)
            except ValidationError as exc:
                _errors(form, exc)
            else:
                if created:
                    messages.success(
                        request,
                        f"Order {order.number} submitted. Print its requisition and send it with "
                        "the specimens.",
                    )
                else:
                    messages.info(request, f"This form was already submitted as {order.number}.")
                return redirect("portal:order", number=order.number)
    else:
        form = OrderForm(right=right)
        formset = Specimens(prefix=SPECIMENS_PREFIX)
    return render(
        request,
        "portal_orders/order_form.html",
        {
            "page_title": "New order",
            "crumbs": [("Orders", reverse("portal:orders")), ("New order", None)],
            "clinician": right.clinician.display_name,
            "form": form,
            "formset": formset,
            "can_add_specimen": len(formset.forms) < MAX_SPECIMENS,
            "cancel_url": reverse("portal:orders"),
        },
    )


def _order(request, number):
    try:
        return with_state(orders_for(ordering_right(request.user))).get(number=number)
    except PortalOrder.DoesNotExist as exc:
        raise Http404("No such order.") from exc


@never_cache
@handles_patient_information
@client_read
@require_safe
def order(request, number):
    found = _order(request, number)
    replacement = None
    if found.closed_outcome == ClosingOutcome.REPLACED:
        # Named only to an account that may open it: it can be for another site or clinician.
        named = orders_for(ordering_right(request.user)).filter(pk=found.replacement_pk)
        replacement = named.values_list("number", flat=True).first()
    access.note(request, AccessKind.RECORD, target=found)
    return render(
        request,
        "portal_orders/portal_order.html",
        {
            "page_title": found.number,
            "crumbs": [("Orders", reverse("portal:orders")), (found.number, None)],
            "order": found,
            "replacement": replacement,
            # The case opens only for an account whose access also covers it.
            "may_open_case": found.case_pk is not None
            and portal_cases(request.user).filter(pk=found.case_pk).exists(),
        },
    )


def requisition_response(request, order, patient_id=None):
    """The requisition as a download, noted with the answer; a page of its own when it cannot be
    made. `patient_id`: the patient of the case accessioned from it, for a staff reader's
    record."""
    try:
        data = render_pdf(order)
    except RenderError:
        logger.error("portal order requisition could not be made")
        return HttpResponse(
            "The requisition could not be made. Contact the laboratory.",
            status=500,
            content_type="text/plain; charset=utf-8",
        )
    access.note(request, AccessKind.FILE, target=order, patient_id=patient_id)
    return file_response(
        data, content_type="application/pdf", size=len(data), filename=f"{order.number}.pdf"
    )


@never_cache
@handles_patient_information
@client_read
@require_safe
def requisition(request, number):
    found = _order(request, number)
    if found.closing_pk is not None:
        raise Http404("This order is closed.")
    return requisition_response(request, found)
