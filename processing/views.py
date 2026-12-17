"""Bench pages for a reviewed cassette roster, its scans and explicit embedding."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.selectors import case_records
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from custody.material import valid_id
from referrals.guards import OUT
from stations.forms import EvidenceForm
from stations.models import Outcome
from stations.views import CAMERA_POLICY, UNKNOWN

from . import evidence, selectors, services
from .forms import RunFilter, RunScanForm, StartConfirmationForm, StartReviewForm
from .models import Run
from .permissions import require_processor

COLUMNS = {
    "run": "pk",
    "processor": "processor",
    "program": "program",
    "started": "started_at",
    "expected": "expected",
    "counted": "counted",
    "missing": "missing",
}


def _status(queryset, filters):
    state = filters.get("state")
    return queryset.filter(ended_at__isnull=state == "open") if state else queryset


def _note(request, items):
    # The roster and a mismatch can name the same case. Keep the roster's reading.
    patients = {}
    for item in items:
        patients.setdefault(item.case_id, item.patient_id)
    for case_id, patient_id in sorted(patients.items()):
        access.note(request, AccessKind.RECORD, target=Case(pk=case_id), patient_id=patient_id)


def _add_errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _read_run(user, pk):
    try:
        return selectors.workspace(user, run_id=pk)
    except Run.DoesNotExist:
        raise Http404 from None


@transaction.non_atomic_requests
@login_required
@require_safe
def run_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=selectors.runs(user),
            columns=COLUMNS,
            default_sort="-started",
            form_class=RunFilter,
            inline=("state",),
            search_fields=("processor", "program", "operator"),
            refine=_status,
            title="Processing runs",
            template="processing/run_list.html",
            placeholder="Processor, program or operator",
            extra=menu_reading(request, user),
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def start(request):
    require_processor(request.user)
    data = request.POST if request.method == "POST" else None
    problem = None
    submitted = None
    edit = data is not None and data.getlist("action") == ["edit"]
    confirming = data is not None and "token" in data and not edit
    if edit or confirming:
        try:
            submitted = StartConfirmationForm(data).submission()
            if confirming:
                pk = services.start(actor=request.user, **submitted)
                return redirect("processing:workspace", pk=pk)
        except ValidationError as exc:
            problem = exc

    with one_reading():
        user = reading_account(request)
        initial = None
        reopened = None
        unavailable = ()
        inaccessible = False
        if submitted:
            try:
                initial, unavailable, inaccessible, reopened = _reviewed_selection(user, submitted)
            except ValidationError as exc:
                problem = exc
        # An unavailable cassette changes the roster. The operator must review it again.
        roster_changed = bool(unavailable) or inaccessible
        entry = StartReviewForm(user, None if edit or roster_changed else data, initial=initial)
        selection = entry.selection() if entry.is_bound else None
        review = None
        if selection:
            try:
                review = selectors.review(user, **selection)
            except ValidationError as exc:
                _add_errors(entry, exc)
        if not submitted and entry.has_error("block_ids", code="invalid_choice"):
            keys = [whole_number(value) for value in data.getlist("block_ids")]
            unavailable = tuple(
                row
                for row in selectors.reviewed_rows(user, [key for key in keys if valid_id(key)])
                if row.status == OUT
            )
        has_choices = bool(review) or entry.fields["block_ids"].queryset.exists()
        if review:
            form = StartConfirmationForm(initial={**selection, "token": review.token})
            displayed = review.rows
        else:
            form = entry
            displayed = reopened or ()
            if reopened is None and has_choices and entry.is_bound:
                # Use the options the widget can display, even when another field is invalid.
                keys = [option.data["value"] for option in entry["block_ids"].subwidgets]
                displayed = selectors.reviewed_rows(user, keys)
        _note(request, [row.item for row in (*displayed, *unavailable)])
        return render(
            request,
            "processing/start.html",
            {
                "page_title": "New processing run",
                "form": form,
                "review": review,
                "unavailable": unavailable,
                "inaccessible": inaccessible,
                "has_choices": has_choices,
                "problem": " ".join(problem.messages) if problem and not roster_changed else "",
                **menu_reading(request, user),
            },
        )


def _reviewed_selection(user, previous):
    evidence.read(user, previous["token"], "start")
    keys = previous["block_ids"]
    rows = selectors.reviewed_rows(user, keys)
    eligible = set(selectors.eligible_blocks(user).filter(pk__in=keys).values_list("pk", flat=True))
    unavailable = tuple(row for row in rows if row.item.pk not in eligible)
    return (
        {**previous, "block_ids": [row.item.pk for row in rows if row.item.pk in eligible]},
        unavailable,
        len(rows) != len(set(keys)),
        rows,
    )


def _selected_row(page, chosen):
    return next((row for row in page.rows if row.expected_id == chosen), None)


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def workspace(request, pk):
    require_processor(request.user)
    result = None
    problem = ""
    chosen = whole_number(request.GET.get("cassette"))
    if request.method == "POST":
        try:
            submission = RunScanForm(request.POST).submission()
            chosen = submission["expected_id"]
            result = services.scan(actor=request.user, run_id=pk, **submission)
        except Run.DoesNotExist:
            raise Http404 from None
        except ValidationError as exc:
            problem = " ".join(exc.messages)

    with one_reading():
        user = reading_account(request)
        page = _read_run(user, pk)
        items = [row.item for row in page.rows]
        if result and result.outcome == Outcome.MISMATCH:
            if case_records(user).filter(pk=result.item.case_id).exists():
                items.append(result.item)
            else:
                problem = "The scanned record is no longer available."
                result = None
        _note(request, items)
        used_row = _selected_row(page, chosen)
        if result and result.outcome == Outcome.MATCHED:
            chosen = page.next_id
        elif not used_row or not used_row.token:
            chosen = page.next_id
        selected = _selected_row(page, chosen)
        form = None
        if selected:
            # A redraw always starts with an empty identifier and location, including a repeat.
            form = RunScanForm(initial={"token": selected.token, "expected_id": chosen})
            form.show_locations(page.locations)
            if problem or result:
                attrs = form.fields["identifier"].widget.attrs
                attrs["aria-describedby"] = "scan-result id_identifier_helptext"
                if problem or result.outcome != Outcome.MATCHED:
                    attrs["aria-invalid"] = "true"
        response = render(
            request,
            "processing/workspace.html",
            {
                "page_title": f"Processing run {pk}",
                "page": page,
                "selected": selected,
                "form": form,
                "result": result,
                "result_row": used_row,
                "problem": problem,
                "unknown": UNKNOWN,
                **menu_reading(request, user),
            },
        )
    if form:
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def end(request, pk):
    require_processor(request.user)
    problem = None
    if request.method == "POST":
        try:
            services.end(actor=request.user, run_id=pk, token=EvidenceForm(request.POST).evidence())
        except Run.DoesNotExist:
            raise Http404 from None
        except ValidationError as exc:
            problem = exc
        else:
            return redirect("processing:workspace", pk=pk)

    with one_reading():
        user = reading_account(request)
        page = _read_run(user, pk)
        if page.ended_at:
            if problem:
                messages.warning(request, " ".join(problem.messages))
            return redirect("processing:workspace", pk=pk)

        _note(request, [row.item for row in page.rows])
        form = EvidenceForm(initial={"token": page.end_token})
        return render(
            request,
            "processing/end.html",
            {
                "page_title": "End processing run",
                "problem": " ".join(problem.messages) if problem else "",
                "page": page,
                "form": form,
                **menu_reading(request, user),
            },
        )


def _read_block(user, case_id, block_id):
    if not valid_id(case_id) or not valid_id(block_id):
        raise Http404
    try:
        return selectors.case_blocks(user, case_id)[block_id]
    except Case.DoesNotExist, KeyError:
        raise Http404 from None


def _embedding_return(request, user, item):
    run_id = whole_number(request.GET.get("run"))
    if valid_id(run_id):
        try:
            page = selectors.workspace(user, run_id=run_id)
        except Run.DoesNotExist:
            pass
        else:
            roster_row = next((row for row in page.rows if row.item.pk == item.pk), None)
            if roster_row:
                chosen = _selected_row(page, whole_number(request.GET.get("cassette")))
                focus = chosen.expected_id if chosen and chosen.token else page.next_id
                return "Processing run", reverse(
                    "processing:workspace",
                    args=[run_id],
                    query={"cassette": focus} if focus else None,
                    fragment=None if focus else f"expected-cassette-{roster_row.expected_id}",
                )
    if item.cancelled or request.headers.get("X-VR-Form") == "1":
        return "Case", reverse(
            "cases:detail", args=[item.case_id], fragment=f"processing-block-{item.pk}"
        )
    return "Slides", reverse("histology:slides", args=[item.case_id], fragment=f"block-{item.pk}")


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def embed(request, case_id, block_id):
    require_processor(request.user)
    if not valid_id(case_id) or not valid_id(block_id):
        raise Http404
    problem = None
    if request.method == "POST":
        try:
            services.embed(
                actor=request.user,
                case_id=case_id,
                block_id=block_id,
                token=EvidenceForm(request.POST).evidence(),
            )
        except Case.DoesNotExist:
            raise Http404 from None
        except ValidationError as exc:
            problem = exc

    with one_reading():
        user = reading_account(request)
        require_processor(user)
        row = _read_block(user, case_id, block_id)
        _note(request, [row.item])
        form = EvidenceForm(initial={"token": row.embed_token}) if row.embed_token else None
        return_label, return_url = _embedding_return(request, user, row.item)
        return render(
            request,
            "processing/embed.html",
            {
                "page_title": "Record embedding",
                "row": row,
                "out": row.status == OUT,
                "form": form,
                "problem": " ".join(problem.messages) if problem else "",
                "return_label": return_label,
                "return_url": return_url,
                **menu_reading(request, user),
            },
        )
