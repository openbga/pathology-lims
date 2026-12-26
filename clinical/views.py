"""Staff pages that order clinical tests on a specimen of a clinical case, cancel an order and
record a result, and the list of the tests to perform.

The forms open from the Clinical tests panel of the case's page and return there; a result opened
from the list returns to the list. The staff who accession cases order and cancel
(cases.permissions), and the people the laboratory names record results (clinical.permissions);
the services check again on the account as they hold it. Each form is drawn from one reading and
leaves an access record of the case. No page shows a patient detail. The result form wears
handles_patient_information: a result is a clinical finding, and an error report must not carry
one. Like a cancelled case's other work pages, the forms answer as missing for one.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import case_facts, part_rows
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AccessKind
from core.patient_information import handles_patient_information
from external_systems.views import _save
from requisitions.status import rejected_parts

from . import results, services
from .forms import CancelForm, OrderForm, ResultForm, WorkFilter
from .models import ClinicalOrder
from .permissions import can_record, require_recorder, require_result_reader
from .selectors import offered_tests, shown_number, waiting_orders

REJECTED = "Specimen {label} was rejected, so no test can be ordered on it."
REJECTED_RESULT = "Specimen {label} was rejected, so no result can be recorded on it."
WORK_TITLE = "Clinical tests to perform"
ORDERED_NAME = "test_version__data__test__name"
WORK_COLUMNS = {
    "specimen": "label",
    "test": (ORDERED_NAME, "pk"),
    "section": ("section_name", "pk"),
    "priority": ("part__case__priority__position", "received_at", "pk"),
    "received": ("received_at", "pk"),
    "ordered": ("ordered_at", "pk"),
}


def _facts(request, pk, require=require_accessioner):
    """The reader and the facts of a clinical case, read together."""
    reader = reading_account(request)
    require(reader)
    facts = case_facts(reader, pk, clinical=True)
    if facts is None or not facts.clinical_workflow:
        raise Http404("No such clinical case.")
    return reader, facts


def _render(request, reader, facts, title, template="clinical/order_form.html", **context):
    case_url = reverse("cases:detail", args=[facts.pk])
    page = render(
        request,
        template,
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
                actor=request.user,
                case_id=pk,
                order_id=order_pk,
                reason=data["reason"],
                result=data["result"],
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
        latest = _latest(found)
        return _render(
            request,
            reader,
            facts,
            "Cancel test order",
            form=form or CancelForm(initial={"result": latest.sequence if latest else 0}),
            order=found,
            result=latest,
            part=next(row for row in part_rows(reader, pk) if row.pk == found.part_id),
            submit_label="Cancel order",
        )


def _latest(order):
    return order.results.select_related("recorded_by").order_by("-sequence").first()


@transaction.non_atomic_requests
@login_required
@require_safe
def work(request):
    with one_reading():
        reader = reading_account(request)
        require_result_reader(reader)

        def refine(orders, cleaned):
            hold = cleaned.get("hold")
            return orders.filter(held=hold == "yes") if hold else orders

        return list_response(
            request,
            queryset=waiting_orders(reader),
            columns=WORK_COLUMNS,
            default_sort="priority",
            form_class=WorkFilter,
            search_fields=("label", ORDERED_NAME, "test__code"),
            filter_fields={"section": "test__section"},
            refine=refine,
            template="clinical/work.html",
            title=WORK_TITLE,
            inline=("section", "hold"),
            placeholder="Specimen or test",
            extra={"can_record": can_record(reader), **menu_reading(request, reader)},
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def result(request, pk, order_pk):
    """Record an order's result, or correct the one it has."""
    require_recorder(request.user)
    if request.GET.get("from") == "list":
        back = reverse("clinical:work", query=return_list_params(request, WorkFilter))
    else:
        back = reverse("cases:detail", args=[pk])
    orders = ClinicalOrder.objects.filter(pk=order_pk, part__case_id=pk).select_related(
        "part", "test_version", "ordered_by"
    )
    form = None
    if request.method == "POST":
        found = orders.first()  # what the order asks for never changes
        if found is None:
            raise Http404("No such order.")
        form = ResultForm(
            request.POST,
            lines=found.ordered["fields"],
            correcting=request.POST.get("expected") not in ("", "0", None),
        )
        if form.is_valid() and _save(
            form,
            lambda data: results.record_result(
                actor=request.user,
                case_id=pk,
                order_id=order_pk,
                expected=data["expected"],
                values=form.values(),
                reason=data.get("reason", ""),
            ),
        ):
            corrected = form.cleaned_data["expected"]
            messages.success(request, "Result corrected." if corrected else "Result recorded.")
            return redirect(back)
    with one_reading():
        reader, facts = _facts(request, pk, require_recorder)
        found = orders.first()
        if found is None:
            raise Http404("No such order.")
        part = next(row for row in part_rows(reader, pk) if row.pk == found.part_id)
        latest = _latest(found)
        refusal = None
        if found.cancelled_at is not None:
            refusal = results.CANCELLED
        elif rejected_parts(pk).filter(part_id=part.pk).exists():
            refusal = REJECTED_RESULT.format(label=part.label)
        elif latest is None and results.on_hold(found.part):
            refusal = results.HELD
        # What was typed stays on the form while a hold, which can be resolved, refuses it.
        if refusal and not (form is not None and refusal == results.HELD):
            messages.info(request, refusal)
            return redirect(back)
        if form is None:
            initial = {"expected": latest.sequence if latest else 0}
            if latest is not None:
                values = {row.field_id: row for row in latest.values.all()}
                for line in found.ordered["fields"]:
                    row = values[line["id"]]
                    initial[results.field_name(line)] = (
                        row.text if row.number is None else shown_number(row.number, line)
                    )
            form = ResultForm(
                lines=found.ordered["fields"], correcting=latest is not None, initial=initial
            )
        name = found.ordered["name"]
        correcting = "reason" in form.fields
        seen = str(form["expected"].value())
        return _render(
            request,
            reader,
            facts,
            f"Correct result of {name}" if correcting else f"Record result of {name}",
            template="clinical/result_form.html",
            form=form,
            order=found,
            part=part,
            result=latest,
            # A form typed over an earlier reading is refused each time: the order opens anew.
            reopen_url=request.get_full_path()
            if seen != str(latest.sequence if latest else 0)
            else "",
            cancel_url=back,
            submit_label="Save correction" if correcting else "Record result",
        )
