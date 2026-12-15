"""Case-scoped consultation history and reviewed actions."""

from contextlib import contextmanager
from datetime import UTC

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from cases.days import laboratory_zone
from cases.models import Case
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from reports.call_forms import call_time
from reports.call_models import CallMethod
from signout.models import DiagnosisRevision

from . import selectors, services
from .forms import CorrelationForm, ReasonForm, ReceiptForm, ResultForm
from .models import Entry, Kind, Outcome, Receipt

TITLE = "Intraoperative consultations"
ACTIONS = {
    "receive": (
        "Record consultation receipt",
        "Consultation receipt recorded.",
        ReceiptForm,
        services.receive,
    ),
    "correct": (
        "Correct consultation receipt",
        "Consultation receipt corrected.",
        ReceiptForm,
        services.correct,
    ),
    "result": (
        "Record preliminary result",
        "Preliminary result recorded.",
        ResultForm,
        services.record_result,
    ),
    "void": ("Void consultation", "Consultation voided.", ReasonForm, services.void),
    "correlate": (
        "Record correlation",
        "Correlation recorded.",
        CorrelationForm,
        services.correlate,
    ),
}
MULTIPLE = {"block_ids", "slide_ids"}


@contextmanager
def _reading(request):
    with one_reading(), timezone.override(laboratory_zone()):
        yield reading_account(request)


def _history_url(case_id, entry_id=None):
    url = reverse("intraoperative:history", args=[case_id])
    return f"{url}#consultation-{entry_id}" if entry_id else url


def _return_to_history(request, case_id, entry_id):
    response = redirect(_history_url(case_id, entry_id))
    current = request.headers.get("HX-Current-URL", "").partition("#")[0]
    if current == request.build_absolute_uri(_history_url(case_id)):
        # A fragment-only redirect leaves the dialog and previous history on screen.
        response.headers["HX-Refresh"] = "true"
    return response


def _note(request, kind, case, entries):
    access.note(request, kind, target=Case(pk=case["pk"]), patient_id=case["patient_id"])
    for entry in entries:
        if not entry["earlier_scope"]:
            continue
        original = entry["receipts"][0]["patient_id"]
        access.note(request, kind, target=Entry(pk=entry["pk"]), patient_id=original)
        # A void can be recorded after a move, before the case moves again.
        receipt = entry["receipt"]
        if (
            kind == AccessKind.HISTORY
            and receipt["voided"]
            and receipt["patient_id"] not in (original, case["patient_id"])
        ):
            access.note(
                request,
                kind,
                target=Receipt(pk=receipt["pk"]),
                patient_id=receipt["patient_id"],
            )


def _receipt(row):
    return {
        **row,
        "kind_label": Kind(row["kind"]).label,
        "received_clock": call_time(row["received_at"]),
        "recorded_clock": call_time(row["recorded_at"]),
    }


def _result(row, receipt):
    call = row["call"]
    return {
        **row,
        "reported_clock": call_time(row["reported_at"]),
        "recorded_clock": call_time(row["recorded_at"]),
        "call": {**call, "method_label": CallMethod(call["method"]).label} if call else None,
        "elapsed": str(row["reported_at"].astimezone(UTC) - receipt["received_at"].astimezone(UTC)),
        "receipt_revision": receipt["revision"],
    }


def _status(case, entry):
    receipt, result, correlation = entry["receipt"], entry["result"], entry["correlation"]
    if receipt["voided"]:
        return "Voided", "neutral"
    if entry["earlier_scope"]:
        return "Earlier case context", "warning"
    if case["cancelled_at"]:
        return "Case cancelled", "neutral"
    if case["issued"]:
        return "Signed out", "success"
    if entry["held"]:
        return "On requisition hold", "hold"
    if not entry["reported"]:
        return "Result pending", "warning"
    if not case["can_read_drafts"]:
        return "Reported", "info"
    if result["receipt_id"] != receipt["pk"] or not result["call_current"]:
        return "Result needs confirmation", "warning"
    if entry["current"]:
        return "Correlated", "success"
    if correlation:
        return "Correlation needs review", "warning"
    return "Correlation pending", "warning"


@sensitive_variables()
def _present(case, entry, draft_revisions):
    receipts = {row["pk"]: _receipt(row) for row in entry["receipts"]}
    results = [_result(row, receipts[row["receipt_id"]]) for row in entry["results"]]
    result_revisions = {row["pk"]: row["revision"] for row in results}
    correlations = [
        {
            **row,
            "outcome_label": Outcome(row["outcome"]).label,
            "recorded_clock": call_time(row["recorded_at"]),
            "receipt_revision": receipts[row["receipt_id"]]["revision"],
            "result_revision": result_revisions[row["result_id"]],
            "draft": draft_revisions.get(row["diagnosis_revision_id"]),
        }
        for row in entry["correlations"]
    ]
    status, tone = _status(case, entry)
    revisions = sorted(
        (
            *(
                {**row, "title": "Voided receipt" if row["voided"] else "Receipt"}
                for row in receipts.values()
            ),
            *({**row, "title": "Preliminary result"} for row in results),
            *({**row, "title": "Correlation"} for row in correlations),
        ),
        key=lambda row: row["recorded_at"],
    )
    return {
        **entry,
        "receipt": receipts[entry["receipt"]["pk"]],
        "result": results[-1] if results else None,
        "correlation": correlations[-1] if correlations else None,
        "receipts": list(receipts.values()),
        "results": results,
        "correlations": correlations,
        "revisions": revisions,
        "has_history": (len(receipts) > 1 or len(results) > 1 or len(correlations) > 1),
        "status": status,
        "tone": tone,
    }


def _draft_revisions(case, entries):
    # Only rows already made visible by the draft-authorized consultation selector.
    keys = {
        row["diagnosis_revision_id"]
        for entry in entries
        for row in entry["correlations"]
        if row["diagnosis_revision_id"]
    }
    return {
        row["pk"]: row
        for row in DiagnosisRevision.objects.filter(case_id=case["pk"], pk__in=keys).values(
            "pk", "number", "parts"
        )
    }


def _page(request, case, template, title, **context):
    crumbs = [
        ("Cases", reverse("cases:list")),
        (case["number"], reverse("cases:detail", args=[case["pk"]])),
    ]
    if title != TITLE:
        crumbs.append((TITLE, _history_url(case["pk"])))
    return render(
        request,
        f"intraoperative/{template}.html",
        {
            **menu_reading(request, request.user),
            "case": case,
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            **context,
        },
    )


@handles_patient_information
@require_GET
@transaction.non_atomic_requests
@login_required
@sensitive_variables()
def history(request, pk):
    try:
        with _reading(request) as reader:
            case, entries = selectors.history(reader, pk)
            _note(request, AccessKind.HISTORY, case, entries)
            drafts = _draft_revisions(case, entries)
            return _page(
                request,
                case,
                "history",
                TITLE,
                entries=[_present(case, entry, drafts) for entry in entries],
            )
    except Case.DoesNotExist as exc:
        raise Http404 from exc


def _title(action, entry):
    if action == "result" and entry["result"]:
        return "Correct preliminary result"
    if action == "correlate" and entry["correlation"]:
        return "Review correlation again"
    return ACTIONS[action][0]


@sensitive_variables()
def _form(request, action, review):
    data = request.POST if request.method == "POST" else None
    form = ACTIONS[action][2](data, review=review)
    if data is None:
        return form, False
    seen = data.getlist("seen")
    if len(seen) != 1 or not constant_time_compare(seen[0], review.seen):
        del form.fields["seen"]
        form.add_error(None, selectors.STALE)
        return form, True
    if any(len(data.getlist(name)) > 1 for name in form.fields.keys() - MULTIPLE):
        form.add_error(None, "Give one answer for each field.")
    return form, False


@sensitive_variables()
def _action_page(request, review, action, form, stale):
    case, entry = review.case, review.entry
    entries = [entry] if entry else []
    _note(request, AccessKind.RECORD, case, entries)
    return _page(
        request,
        case,
        "action",
        _title(action, entry),
        entry=_present(case, entry, _draft_revisions(case, entries)) if entry else None,
        received_clock=call_time(case["received_at"]),
        diagnosis=review.diagnosis,
        form=form,
        action=action,
        stale=stale,
        no_submit=stale or (action == "result" and not review.calls),
        no_calls=action == "result" and not review.calls,
        destructive=action == "void",
        cancel_url=_history_url(case["pk"], entry["pk"] if entry else None),
    )


def _errors(form, exc):
    if hasattr(exc, "error_dict"):
        for field, errors in exc.error_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, exc)


@sensitive_variables()
def _action(request, pk, action, entry_id):
    with _reading(request) as reader:
        review = selectors.review(reader, pk, action, entry_id)
        form, stale = _form(request, action, review)
        if isinstance(form, ReceiptForm) and "receiver_page" in request.POST and not stale:
            form.errors.clear()
            form.fields["received_by_id"].widget.attrs["autofocus"] = True
            return _action_page(request, review, action, form, stale)
        if not form.is_valid():
            return _action_page(request, review, action, form, stale)
    values = {"actor": reader, "case_id": pk, **form.cleaned_data}
    if entry_id is not None:
        values["entry_id"] = entry_id
    try:
        saved = ACTIONS[action][3](**values)
    except ValidationError as exc:
        with _reading(request) as reader:
            review = selectors.review(reader, pk, action, entry_id)
            form, stale = _form(request, action, review)
            if form.is_valid():
                _errors(form, exc)
            return _action_page(request, review, action, form, stale)
    messages.success(request, ACTIONS[action][1])
    return _return_to_history(request, pk, saved.entry_id)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
@sensitive_variables()
def action_page(request, pk, *, action, entry_id=None):
    try:
        return _action(request, pk, action, entry_id)
    except (PermissionDenied, Case.DoesNotExist, Entry.DoesNotExist) as exc:
        if request.method == "POST" and len(request.POST.get("seen", "")) == 64:
            # The original action may have lost eligibility while the form was open.
            try:
                with _reading(request) as reader:
                    _, entries = selectors.history(reader, pk)
                    if entry_id is not None and all(entry["pk"] != entry_id for entry in entries):
                        raise Http404 from exc
            except Case.DoesNotExist as missing:
                raise Http404 from missing
            messages.warning(
                request, "This action is no longer available. Review the consultation history."
            )
            return _return_to_history(request, pk, entry_id)
        if isinstance(exc, PermissionDenied):
            raise
        raise Http404 from exc
