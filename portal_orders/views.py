"""Portal orders for the staff who receive specimens: the list, one order, its requisition,
accessioning its case, linking it to a case accessioned without it, and closing an order that will
not be accessioned.

The list and the order's page show what was asked for and by whom, and never the patient. The
requisition, the accession page and the page that links a case hold the patient's details: they need
Can view patient information, after Confirm it is you where the laboratory asks for it
(core.reveal_confirmation). Once the order has a case, staff who may open the case download the
requisition too. Removing a link needs the same permission and shows no patient. Closing and
reopening an order show no patient and need no more than the role.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from accounts.acting import holding
from cases.forms import quiet
from cases.models import Case, case_label
from cases.selectors import part_rows
from cases.views import accession_page
from catalog.views import _contention, _errors
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading, portal_order_limit_text
from core.lists import list_response
from core.models import AccessKind, Lab
from core.patient_information import handles_patient_information, may_view

from . import linking
from .accession import NEEDS_VIEW, linked_case
from .closing import close_order, closings_of, find_replacement, reopen_order
from .forms import CloseForm, LinkForm, ReopenForm, UnlinkForm
from .models import ClosingOutcome, PortalOrder
from .permissions import can_read, require_reader
from .portal_views import requisition_response
from .waiting import collection_cutoff, order_filters, staff_orders, with_wait, without_patient

TITLE = "Portal orders"
COLUMNS = {
    "number": "pk",
    "client": ("client_name", "site_name"),
    "collected": "collected_on",
    "submitted": ("submitted_at", "pk"),
}


@login_required
@require_safe
def order_list(request):
    orders = staff_orders(request.user)
    lab, now = Lab.objects.filter(pk=1).first(), timezone.now()
    cutoff = collection_cutoff(now, lab)
    # A saved link to the late orders must show a filter error if the limit was cleared.
    show_limit = cutoff is not None or request.GET.get("limit")
    return list_response(
        request,
        queryset=orders,
        columns=COLUMNS,
        default_sort="-submitted",
        template="portal_orders/list.html",
        title=TITLE,
        inline=("client", "case", "limit") if show_limit else ("client", "case"),
        more=("submitted_from", "submitted_to"),
        placeholder="Request number or organization",
        extra={"order_limit": portal_order_limit_text(lab)},
        present=lambda page: with_wait(page, now, cutoff),
        **order_filters(cutoff),
    )


def _history(closings, links):
    """Each closing and reopening of an order, and each link made afterwards and its removal, oldest
    first."""
    entries = []
    for link in links:
        label = case_label(link.case.number, link.case.is_demonstration)
        entries.append(
            {
                "title": f"Linked to case {label}, accessioned without this order",
                "at": link.accessioned_at,
                "actor": link.accessioned_by,
                "reason": link.reason,
            }
        )
        if hasattr(link, "removal"):
            entries.append(
                {
                    "title": f"Link to case {label} removed",
                    "at": link.removal.removed_at,
                    "actor": link.removal.removed_by,
                    "reason": link.removal.reason,
                }
            )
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
    return sorted(entries, key=lambda entry: entry["at"])


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_safe
def order_detail(request, number):
    with one_reading():
        reader = reading_account(request)
        now, lab = timezone.now(), Lab.objects.filter(pk=1).first()
        found = staff_orders(reader).filter(number=number)
        order = next(iter(with_wait(found, now, collection_cutoff(now, lab))), None)
        if order is None:
            raise Http404("No such order.")
        closings, links = closings_of(order), linking.links_of(order)
        viewer = may_view(reader)
        context = {
            "page_title": order.number,
            "crumbs": [(TITLE, reverse("portal_orders:list")), (order.number, None)],
            "order": order,
            "closing": closings[-1] if order.closing_pk is not None else None,
            "history": _history(closings, links),
            "may_open_requisition": viewer,
            "may_unlink": viewer and linking.removable(links) is not None,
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


def _with_patient(request, number, needs, closed):
    """(the order read in full, None) for a page that gives it a case, or (None, the answer in its
    place). Who may use the page is decided before anything of the patient is read, and again by the
    service that saves. `needs` says what a reader without the capability lacks, and `closed` what a
    closed order waits for."""
    detail = reverse("portal_orders:detail", args=[number])
    with transaction.atomic(), holding(request.user) as current:
        if current is None:
            raise Http404("No such order.")
        require_reader(current)
        if not may_view(current):
            raise PermissionDenied(needs)
        found = without_patient().filter(number=number).first()
        if found is None:
            raise Http404("No such order.")
        # A form already open is answered by the service, with what was typed kept.
        if request.method == "GET" and found.case_pk is not None:
            label = case_label(found.case_number, found.case_demonstration)
            messages.info(request, f"{number} already has case {label}.")
            return None, redirect(detail)
        if request.method == "GET" and found.closing_pk is not None:
            messages.info(request, f"{number} is closed. {closed}")
            return None, redirect(detail)
        if not reveal_confirmation.may_reveal(request):
            return None, reveal_confirmation_views.ask(request)
        return PortalOrder.objects.select_related("client").get(number=number), None


@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def accession(request, number):
    """The accessioning form, started from the order."""
    detail = reverse("portal_orders:detail", args=[number])
    order, answer = _with_patient(request, number, NEEDS_VIEW, "Reopen it to accession its case.")
    if answer is not None:
        return answer
    if request.method == "GET" and not order.client.is_active:
        messages.warning(
            request, f"{number} cannot be accessioned while {order.client} is deactivated."
        )
        return redirect(detail)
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
    order = without_patient().filter(number=number).first()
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
                messages.info(request, f"{number} has case {label}.")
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


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def link(request, number):
    """Link an order without a case to one accessioned without it. The case the typed number names
    is shown beside the order before anything can be saved: the page sends back the evidence of what
    it showed (`shown`), and a case shown anew needs its own comparison."""
    order, answer = _with_patient(
        request, number, linking.NEEDS_VIEW, "Reopen it to link its case."
    )
    if answer is not None:
        return answer
    form, saving = LinkForm(), False
    if request.method == "POST":
        data = request.POST.copy()
        form = LinkForm(data)
        saving = bool(data.get("shown")) and "show_case" not in data
        if not saving:
            quiet(form)
        elif form.is_valid():
            values = {
                name: value for name, value in form.cleaned_data.items() if name != "compared"
            }
            if _save(
                form,
                lambda: linking.link_case(actor=request.user, order_id=order.pk, **values),
            ):
                messages.success(request, f"{number} linked to case {values['case_number']}.")
                return redirect("portal_orders:detail", number=number)
    address = reverse("portal_orders:link", args=[number])
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        if not may_view(reader):
            raise PermissionDenied(linking.NEEDS_VIEW)
        case, parts = None, []
        if request.method == "POST":
            try:
                case = linking.find_case(reader, order, data.get("case_number"))
            except ValidationError as exc:
                if "case_number" not in form.errors:
                    _errors(form, exc)
            shown = linking.evidence(reader, order, case) if case is not None else ""
            if data.get("shown") != shown:
                refused = "case_number" in form.errors or form.non_field_errors()
                if saving and case is not None and not refused:
                    # Another field was refused first: say that the comparison changed too.
                    try:
                        linking.check_shown(data["shown"], shown)
                    except ValidationError as exc:
                        _errors(form, exc)
                data["shown"] = shown
                data.pop("compared", None)
        access.note(request, AccessKind.REVEALED, target=order)
        if case is not None:
            parts = part_rows(reader, case.pk)
            access.note(
                request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_pk
            )
        return render(
            request,
            "portal_orders/link.html",
            {
                "page_title": "Link to a case",
                "crumbs": [
                    (TITLE, reverse("portal_orders:list")),
                    (number, reverse("portal_orders:detail", args=[number])),
                    ("Link to a case", None),
                ],
                "cancel_url": reverse("portal_orders:detail", args=[number]),
                "address": address,
                "order": order,
                "form": form,
                "case": case,
                "parts": parts,
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def unlink(request, number):
    """Remove the link of a case accessioned without the order."""
    require_reader(request.user)
    if not may_view(request.user):
        raise PermissionDenied(linking.NEEDS_VIEW)
    form = None
    if request.method == "POST":
        order = _found(number)
        form = UnlinkForm(request.POST)
        if form.is_valid() and _save(
            form,
            lambda: linking.unlink_case(actor=request.user, order_id=order.pk, **form.cleaned_data),
        ):
            messages.success(request, f"Link of {number} removed.")
            return redirect("portal_orders:detail", number=number)
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        if not may_view(reader):
            raise PermissionDenied(linking.NEEDS_VIEW)
        order = _found(number)
        made = linking.removable(linking.links_of(order))
        if form is None:
            if made is None:
                messages.info(request, f"{number} has no link to remove.")
                return redirect("portal_orders:detail", number=number)
            form = UnlinkForm(initial={"seen": made.pk})
        return _draw(
            request,
            order,
            "portal_orders/unlink.html",
            "Remove link",
            form=form,
            link=made,
            **menu_reading(request, reader),
        )
