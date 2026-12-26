"""Staff pages that order clinical tests on a specimen of a clinical case and cancel an order.

Both open from the Clinical tests panel of the case's page and return there. The staff who
accession cases use them (cases.permissions); the services check again on the account as they hold
it. Each page is drawn from one reading and leaves an access record of the case. No page shows a
patient detail. Like a cancelled case's other work pages, they answer as missing for one.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import case_facts, part_rows
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from external_systems.views import _save
from requisitions.status import rejected_parts

from . import services
from .forms import CancelForm, OrderForm
from .models import ClinicalOrder
from .selectors import offered_tests

REJECTED = "Specimen {label} was rejected, so no test can be ordered on it."


def _facts(request, pk):
    """The reader and the facts of a clinical case, read together."""
    reader = reading_account(request)
    require_accessioner(reader)
    facts = case_facts(reader, pk, clinical=True)
    if facts is None or not facts.clinical_workflow:
        raise Http404("No such clinical case.")
    return reader, facts


def _render(request, reader, facts, title, **context):
    case_url = reverse("cases:detail", args=[facts.pk])
    page = render(
        request,
        "clinical/order_form.html",
        {
            "page_title": title,
            "crumbs": [("Cases", reverse("cases:list")), (facts.number, case_url), (title, None)],
            "case": facts,
            "cancel_url": case_url,
            **menu_reading(request, reader),
            **context,
        },
    )
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return page


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def order(request, pk, part_pk):
    require_accessioner(request.user)
    form = None
    if request.method == "POST":
        form = OrderForm(request.POST, offered=offered_tests(part_pk))

        def save(data):
            services.order_tests(
                actor=request.user,
                case_id=pk,
                part_id=part_pk,
                test_ids=[test.pk for test in data["tests"]],
            )

        if form.is_valid() and _save(form, save):
            count = len(form.cleaned_data["tests"])
            messages.success(request, "Test ordered." if count == 1 else f"{count} tests ordered.")
            return redirect("cases:detail", pk=pk)
    with one_reading():
        reader, facts = _facts(request, pk)
        part = next((row for row in part_rows(reader, pk) if row.pk == part_pk), None)
        if part is None:
            raise Http404("No such specimen.")
        if rejected_parts(pk).filter(part_id=part_pk).exists():
            messages.info(request, REJECTED.format(label=part.label))
            return redirect("cases:detail", pk=pk)
        offered = offered_tests(part_pk)
        if form is None:
            form = OrderForm(offered=offered)
        return _render(
            request,
            reader,
            facts,
            f"Order tests on specimen {part.designator}",
            form=form,
            part=part,
            offers=offered.exists(),
            submit_label="Order tests",
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def cancel(request, pk, order_pk):
    require_accessioner(request.user)
    form = CancelForm(request.POST) if request.method == "POST" else None
    if (
        form is not None
        and form.is_valid()
        and _save(
            form,
            lambda data: services.cancel_order(
                actor=request.user, case_id=pk, order_id=order_pk, reason=data["reason"]
            ),
        )
    ):
        messages.success(request, "Order cancelled. It stays on the case with its reason.")
        return redirect("cases:detail", pk=pk)
    with one_reading():
        reader, facts = _facts(request, pk)
        found = (
            ClinicalOrder.objects.filter(pk=order_pk, part__case_id=pk)
            .select_related("test_version", "ordered_by")
            .first()
        )
        if found is None:
            raise Http404("No such order.")
        if found.cancelled_at is not None:
            messages.info(request, services.ORDER_CANCELLED)
            return redirect("cases:detail", pk=pk)
        return _render(
            request,
            reader,
            facts,
            "Cancel test order",
            form=form or CancelForm(),
            order=found,
            part=next(row for row in part_rows(reader, pk) if row.pk == found.part_id),
            submit_label="Cancel order",
        )
