"""Staff pages that order clinical tests on a specimen of a clinical case, cancel an order, and
record and review a result, and the lists of the tests to perform and the results to review.

The forms open from the Clinical tests panel of the case's page and return there; one opened from a
list returns to the list. The staff who accession cases order and cancel (cases.permissions), and
the people the laboratory names record and review results (clinical.permissions); the services
check again on the account as they hold it. Each form is drawn from one reading and leaves an
access record of the case. No page shows a patient detail. The pages that show a result wear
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
from reports import clinical_fields
from reports.call_selectors import can_flag_result
from reports.models import Report
from requisitions.status import rejected_parts

from . import results, reviews, services
from .forms import CancelForm, OrderForm, ResultForm, ReviewForm, WorkFilter
from .models import ClinicalOrder
from .permissions import (
    can_record,
    can_review,
    require_recorder,
    require_result_reader,
    require_reviewer,
)
from .selectors import (
    offered_tests,
    result_lines,
    results_to_review,
    typed,
    waiting_orders,
)

REJECTED = "Specimen {label} was rejected, so no test can be ordered on it."
REJECTED_RESULT = "Specimen {label} was rejected, so no result can be recorded on it."
REJECTED_REVIEW = "Specimen {label} was rejected, so its results take no review."
CORRECTED_SIGNED = (
    "The signed report does not change by itself. After someone else reviews the correction, ask a "
    "pathologist to amend the report if it gives another result."
)
REVIEWED_SIGNED = (
    "The signed report still gives the earlier result. Ask a pathologist to amend the report."
)
WORK_TITLE = "Clinical tests to perform"
REVIEW_TITLE = "Clinical results to review"
ORDERED_NAME = "test_version__data__test__name"
WORK_COLUMNS = {
    "specimen": "label",
    "test": (ORDERED_NAME, "pk"),
    "section": ("section_name", "pk"),
    "priority": ("part__case__priority__position", "received_at", "pk"),
    "received": ("received_at", "pk"),
    "ordered": ("ordered_at", "pk"),
}
REVIEW_COLUMNS = {
    "specimen": "label",
    "test": (f"order__{ORDERED_NAME}", "pk"),
    "section": ("section_name", "pk"),
    "priority": ("order__part__case__priority__position", "received_at", "pk"),
    "received": ("received_at", "pk"),
    "recorded": ("recorded_at", "pk"),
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


def _signed(case_id):
    return Report.objects.filter(case_id=case_id).exists()


def _latest(order):
    results = order.results.select_related("recorded_by", "review__reviewed_by")
    return results.order_by("-sequence").first()


def _list(request, rows, columns, template, title, may, to=""):
    """One of the two lists: `rows` as clinical.selectors lists them for the reader, reached `to`
    their order, and what the reader `may` do there."""
    with one_reading():
        reader = reading_account(request)
        require_result_reader(reader)

        def refine(queryset, cleaned):
            hold = cleaned.get("hold")
            return queryset.filter(held=hold == "yes") if hold else queryset

        return list_response(
            request,
            queryset=rows(reader),
            columns=columns,
            default_sort="priority",
            form_class=WorkFilter,
            search_fields=("label", f"{to}{ORDERED_NAME}", f"{to}test__code"),
            filter_fields={"section": f"{to}test__section"},
            refine=refine,
            template=template,
            title=title,
            inline=("section", "hold"),
            placeholder="Specimen or test",
            extra={
                "may": may(reader),
                "may_flag": can_flag_result(reader),
                "reader_pk": reader.pk,
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_safe
def work(request):
    return _list(
        request, waiting_orders, WORK_COLUMNS, "clinical/work.html", WORK_TITLE, can_record
    )


@transaction.non_atomic_requests
@login_required
@require_safe
def to_review(request):
    return _list(
        request,
        results_to_review,
        REVIEW_COLUMNS,
        "clinical/to_review.html",
        REVIEW_TITLE,
        can_review,
        to="order__",
    )


def _back(request, pk, listed):
    """Where a form returns: the list it was opened from, as it was filtered, or the case."""
    if request.GET.get("from") == "list":
        return reverse(listed, query=return_list_params(request, WorkFilter))
    return reverse("cases:detail", args=[pk])


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def result(request, pk, order_pk):
    """Record an order's result, or correct the one it has."""
    require_recorder(request.user)
    back = _back(request, pk, "clinical:work")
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
                not_given=data["not_given"],
                not_given_reason=data["not_given_reason"],
                reason=data.get("reason", ""),
            ),
        ):
            corrected = form.cleaned_data["expected"]
            messages.success(request, "Result corrected." if corrected else "Result recorded.")
            if _signed(pk):
                messages.info(request, CORRECTED_SIGNED)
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
                    initial[results.field_name(line)] = typed(row, line)
                    if row.not_given:
                        initial.setdefault("not_given", []).append(line["id"])
                        initial["not_given_reason"] = row.not_given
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
            signed=_signed(pk),
            # A form typed over an earlier reading is refused each time: the order opens anew.
            reopen_url=request.get_full_path()
            if seen != str(latest.sequence if latest else 0)
            else "",
            cancel_url=back,
            submit_label="Save correction" if correcting else "Record result",
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def review(request, pk, order_pk):
    """Show an order's latest result to the person who reviews it, and mark it reviewed."""
    require_reviewer(request.user)
    back = _back(request, pk, "clinical:to-review")
    form = ReviewForm(request.POST) if request.method == "POST" else None
    if (
        form is not None
        and form.is_valid()
        and _save(
            form,
            lambda data: reviews.review_result(
                actor=request.user, case_id=pk, order_id=order_pk, result=data["result"]
            ),
        )
    ):
        messages.success(request, "Result marked reviewed.")
        if order_pk in clinical_fields.unreported(pk):
            messages.info(request, REVIEWED_SIGNED)
        return redirect(back)
    with one_reading():
        reader, facts = _facts(request, pk, require_reviewer)
        found = (
            ClinicalOrder.objects.filter(pk=order_pk, part__case_id=pk)
            .select_related("part", "test_version")
            .first()
        )
        if found is None:
            raise Http404("No such order.")
        part = next(row for row in part_rows(reader, pk) if row.pk == found.part_id)
        recorded = list(
            found.results.select_related("recorded_by", "review__reviewed_by")
            .prefetch_related("values")
            .order_by("-sequence")
        )
        latest = recorded[0] if recorded else None
        if rejected_parts(pk).filter(part_id=part.pk).exists():
            refusal = REJECTED_REVIEW.format(label=part.label)
        else:
            refusal = reviews.refusal(reader, found, latest)
        if refusal:
            messages.info(request, refusal)
            return redirect(back)
        for row in recorded:
            row.lines = result_lines(found, {value.field_id: value for value in row.values.all()})
        form = form or ReviewForm(initial={"result": latest.sequence})
        return _render(
            request,
            reader,
            facts,
            f"Review result of {found.ordered['name']}",
            template="clinical/review_form.html",
            form=form,
            order=found,
            part=part,
            result=latest,
            earlier=recorded[1:],
            signed=_signed(pk),
            # A form opened on an earlier result is refused each time: the order opens anew.
            reopen_url=request.get_full_path()
            if str(form["result"].value()) != str(latest.sequence)
            else "",
            cancel_url=back,
            submit_label="Mark reviewed",
        )
