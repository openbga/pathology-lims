"""Pages that record the lots of a run and trace a lot to its runs, slides and cases."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from cases.status import label_of
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lab_profile_views import menu_reading
from core.lists import list_response

from . import lot_services, lots, selectors
from .forms import LotForm, LotReasonForm
from .models import Lot, Run
from .permissions import require_stainer
from .views import _add_errors, _run_status

LOT_COLUMNS = {
    "material": "name",
    "lot": "lot_number",
    "expiry": "expires_on",
    "run": "run_id",
    "started": ("started_at", "pk"),
    "slides": "counted",
    "cases": "cases",
}
SLIDE_COLUMNS = {
    "slide": ("case_number", "identifier"),
    "run": "run_id",
    "started": ("started_at", "pk"),
}
DETAILS = ("name", "manufacturer", "lot_number", "expires_on")


def _dated(row):
    return {
        "status": _run_status(row["outcome"]),
        "expired": lots.expired(row["expires_on"], row["started_at"]),
    }


@transaction.non_atomic_requests
@login_required
@require_safe
def lots_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=selectors.lot_uses(user),
            columns=LOT_COLUMNS,
            default_sort="-started",
            form_class=SearchFilter,
            search_fields=("name", "manufacturer", "lot_number"),
            title="Lots",
            template="stain_runs/lots.html",
            placeholder="Material, manufacturer or lot number",
            present=lambda rows: [{**row, **_dated(row)} for row in rows],
            extra=menu_reading(request, user),
        )


def _slide_rows(user, rows):
    rows = list(rows)
    statuses = selectors.case_statuses(user, {row["case_id"] for row in rows})
    readable = selectors.readable_run_ids(user, {row["run_id"] for row in rows})
    return [
        {
            **row,
            **_dated(row),
            "case_status": label_of(statuses[row["case_id"]]),
            "case_cancelled": statuses[row["case_id"]] == "cancelled",
            "run_readable": row["run_id"] in readable,
        }
        for row in rows
    ]


@transaction.non_atomic_requests
@login_required
@require_safe
def lot(request, pk):
    with one_reading():
        user = reading_account(request)
        try:
            found = selectors.lot_record(user, pk)
        except Lot.DoesNotExist:
            raise Http404 from None
        return list_response(
            request,
            queryset=selectors.lot_slides(user, found),
            columns=SLIDE_COLUMNS,
            default_sort="slide",
            form_class=SearchFilter,
            search_fields=("identifier", "stain_code"),
            title=f"Lot {found.lot_number}",
            template="stain_runs/lot.html",
            placeholder="Slide or case number, or stain code",
            present=lambda rows: _slide_rows(user, rows),
            extra={"lot": found, **menu_reading(request, user)},
        )


def _run(user, pk):
    try:
        return selectors.run_record(user, pk)
    except Run.DoesNotExist:
        raise Http404 from None


def _form_page(request, pk, *, title, submit_label, build, save, saved, lot_pk=None):
    """Draw one lot form, or save it. A refused save keeps what was typed."""
    require_stainer(request.user)
    back = reverse("stain_runs:workspace", args=[pk])
    data = request.POST if request.method == "POST" else None
    with one_reading():
        user = reading_account(request)
        run = _run(user, pk)
        ended = hasattr(run, "result")
        entry = None
        if lot_pk is not None:
            entry = Lot.objects.filter(run=run, pk=lot_pk).select_related("replacement").first()
            if entry is None:
                raise Http404
            if data is None and (entry.removed or hasattr(entry, "replacement")):
                messages.warning(request, lot_services.CHANGED)
                return redirect(back)
        form = build(data, entry, ended)
        menu = menu_reading(request, user)
    if data is not None and form.is_valid():
        target = {} if entry is None else {"lot_id": entry.pk}
        try:
            save(actor=request.user, run_id=pk, **target, **form.cleaned_data)
        except Run.DoesNotExist:
            raise Http404 from None
        except ValidationError as exc:
            if "reason" in getattr(exc, "error_dict", {}) and "reason" not in form.fields:
                # The run ended after the form was built. Draw it again with the reason.
                ended, form = True, build(data, entry, True)
            else:
                _add_errors(form, exc)
        else:
            messages.success(request, saved)
            # No fragment: the dialog would only move the run page, not load it again.
            return redirect(back)
    return render(
        request,
        "stain_runs/lot_form.html",
        {
            "page_title": title,
            "run_id": pk,
            "form": form,
            "ended": ended,
            "entry": entry,
            "removing": save is lot_services.remove_lot,
            "submit_label": submit_label,
            "cancel_url": back,
            **menu,
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def record(request, pk):
    return _form_page(
        request,
        pk,
        title="Record lot",
        submit_label="Record lot",
        build=lambda data, entry, ended: LotForm(data, needs_reason=ended),
        save=lot_services.record_lot,
        saved="Lot recorded.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def correct(request, pk, lot_pk):
    return _form_page(
        request,
        pk,
        title="Correct lot",
        submit_label="Save correction",
        build=lambda data, entry, ended: LotForm(
            data, needs_reason=True, initial={field: getattr(entry, field) for field in DETAILS}
        ),
        save=lot_services.correct_lot,
        saved="Lot corrected. The earlier entry stays in the history.",
        lot_pk=lot_pk,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def remove(request, pk, lot_pk):
    return _form_page(
        request,
        pk,
        title="Remove lot",
        submit_label="Remove lot",
        build=lambda data, entry, ended: LotReasonForm(data),
        save=lot_services.remove_lot,
        saved="Lot removed. The earlier entry stays in the history.",
        lot_pk=lot_pk,
    )
