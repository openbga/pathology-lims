"""Staff history, receipt and reading of the outside originals on one send-out."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.roles import PATIENT_CAPABILITY, require_capability
from attachments.services import may_withdraw
from cases.permissions import can_accession, require_accessioner
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.patient_information import handles_patient_information, may_view
from reports import referrals as report_summaries

from . import directory, dispatch_evidence, dispatch_selectors, sources
from . import source_selectors as read
from .dispatch_views import _errors
from .models import DispatchAction, dispatch_number
from .source_files import discard_names
from .source_forms import OriginalReasonForm, ReceiveForm, ReviewForm, without_private

HISTORY = "referrals:source-history"
TITLES = {
    read.UPLOAD: "Receive original report",
    read.REVIEW: "Review original after patient move",
    read.WITHDRAW: "Withdraw original",
}
SUCCESS = {
    read.UPLOAD: "Original report received.",
    read.REVIEW: "Original report reviewed against the current patient.",
    read.WITHDRAW: "Original report withdrawn.",
}


def _page(request, scope, *, operation=None, source_id=None):
    reader = reading_account(request)
    if operation:
        require_accessioner(reader)
        require_capability(reader, PATIENT_CAPABILITY)
        if operation == read.WITHDRAW and not may_withdraw(reader):
            raise PermissionDenied
    case_id, dispatch_id = scope["case_id"], scope["dispatch_id"]
    try:
        page = read.history(reader, case_id, dispatch_id)
        case = dispatch_selectors._case(reader, case_id, records=True)
        sent = dispatch_selectors._request(case, dispatch_id)
    except ObjectDoesNotExist:
        raise Http404 from None
    row = next((entry for entry in page.rows if entry.pk == source_id), None)
    if source_id is not None and row is None:
        raise Http404
    number = dispatch_number(case.number, sent.sequence)
    action, test = sent.revisions.order_by("-sequence").values_list("action", "test")[0]
    sent_action = DispatchAction(action)
    case_url = reverse("cases:detail", args=[case_id])
    send_out = reverse("referrals:dispatch-detail", kwargs=scope)
    back = reverse(HISTORY, kwargs=scope)
    title = TITLES[operation] if operation else "Original reports"
    crumbs = [
        ("Cases", reverse("cases:list")),
        (case.number, case_url),
        (number, send_out),
    ]
    if operation:
        crumbs.append(("Original reports", back))
    crumbs.append((title, None))
    return reader, {
        "page_title": title,
        "crumbs": crumbs,
        "case_id": case_id,
        "dispatch_id": dispatch_id,
        "history": page,
        "history_url": back,
        "row": row,
        "number": number,
        "sent_action": sent_action,
        "receipt_unavailable": _receipt_unavailable(case.cancelled_at, sent_action, page),
        "test": test,
        "case_number": case.number,
        "case_url": case_url,
        "cancelled": bool(case.cancelled_at),
        "signed": bool(case.target_id),
        "can_intake": can_accession(reader) and may_view(reader),
        **menu_reading(request, reader),
    }


def _receipt_unavailable(cancelled, sent_action, history):
    if cancelled:
        return "This case was cancelled. Its receipts are available in history."
    if sent_action == DispatchAction.CANCELLED:
        return "The report request was cancelled."
    if sent_action == DispatchAction.VOIDED:
        return "This send-out was voided."
    if history.can_upload and not history.token:
        return "Ask a supervisor to make the performing laboratories available in the register."
    return ""


@transaction.non_atomic_requests
@handles_patient_information
@never_cache
@login_required
@require_safe
def history(request, case_id, dispatch_id):
    with one_reading():
        reader, context = _page(request, {"case_id": case_id, "dispatch_id": dispatch_id})
        status = report_summaries.status(reader, case_id, dispatch_id)
        context.update(
            summary_status=status,
            originals=[(row, status.issued.get(row.pk)) for row in context["history"].rows],
        )
        if status.addendum:
            context["summary_addendum_url"] = reverse(
                "reports:add_addendum",
                args=[status.addendum.current_target_number],
                query={"referral": status.addendum.pk},
            )
        dispatch_selectors.note(request, reader, case_id)
        return render(request, "referrals/source_history.html", context)


def _receipt_input(view):
    """Separate private fields before even a login redirect or an unavailable case."""

    @wraps(view)
    def minimized(request, *args, **kwargs):
        if request.method == "POST" and kwargs["operation"] == read.UPLOAD:
            kwargs["receipt"] = request.POST
            request.POST = without_private(request.POST)
            discard_names(request.FILES)
            # Django's multipart handlers also retain the last part's metadata.
            for handler in request.upload_handlers:
                handler.file_name = handler.content_type = None
                handler.charset = handler.content_type_extra = None
        return view(request, *args, **kwargs)

    return minimized


def _form(request, context, operation, token, receipt):
    if operation == read.UPLOAD:
        if request.method == "POST":
            return ReceiveForm(receipt, request.FILES, history=context["history"])
        return ReceiveForm(initial={"token": token}, history=context["history"])
    form_type = ReviewForm if operation == read.REVIEW else OriginalReasonForm
    if request.method == "POST":
        return form_type(request.POST)
    return form_type(initial={"token": token})


def _token(context, operation):
    if operation == read.UPLOAD:
        return context["history"].token
    row = context["row"]
    return row.review_token if operation == read.REVIEW else row.withdraw_token


def _stale(reader, context, operation, submitted, current):
    source_id = context["row"].pk if context["row"] else None
    try:
        before, now = (
            dispatch_evidence.read(
                reader, operation, context["case_id"], context["dispatch_id"], source_id, token
            )
            for token in (submitted, current)
        )
    except ValidationError:
        return True
    return before.reading != now.reading


def _show(request, reader, context, form, operation, token, *, failed=False):
    stale = failed or (
        form.is_bound and _stale(reader, context, operation, form.data.get("token"), token)
    )
    if operation == read.UPLOAD and form.is_bound:
        form.forget_private()
    dispatch_selectors.note(request, reader, context["case_id"])
    return render(
        request,
        "referrals/source_action.html",
        {
            **context,
            "form": form if token or form.is_bound else None,
            "receiving": operation == read.UPLOAD,
            "reviewing": operation == read.REVIEW,
            "withdrawing": operation == read.WITHDRAW,
            "stale": stale,
            "cancel_url": context["history_url"],
        },
    )


def _save(actor, scope, operation, source_id, values):
    if operation == read.UPLOAD:
        sources.upload(
            actor=actor,
            **scope,
            token=values["token"],
            report_number=values["report_number"],
            laboratory_revision_ids=values["laboratory_codes"],
            upload=values["upload"],
            reason=values["reason"],
            patient_confirmed=values["patient_confirmed"],
        )
    else:
        change = sources.review if operation == read.REVIEW else sources.withdraw
        change(
            actor=actor,
            **scope,
            source_id=source_id,
            token=values["token"],
            reason=values["reason"],
        )


@transaction.non_atomic_requests
@handles_patient_information
@never_cache
@_receipt_input
@login_required
@require_http_methods(["GET", "POST"])
def edit(request, case_id, dispatch_id, *, operation, source_id=None, receipt=None):
    scope = {"case_id": case_id, "dispatch_id": dispatch_id}
    with one_reading():
        reader, context = _page(request, scope, operation=operation, source_id=source_id)
        token = _token(context, operation)
        form = _form(request, context, operation, token, receipt)
        if not form.is_valid():
            return _show(request, reader, context, form, operation, token)

    # The service rechecks the submitted evidence under locks and can accept an exact retry.
    try:
        _save(reader, scope, operation, source_id, form.cleaned_data)
    except ObjectDoesNotExist:
        raise Http404 from None
    except ValidationError as error:
        failed = getattr(error, "code", None) == "changed" or error.messages == [directory.STALE]
        if not failed:
            _errors(form, error)
        with one_reading():
            reader, context = _page(request, scope, operation=operation, source_id=source_id)
            return _show(
                request, reader, context, form, operation, _token(context, operation), failed=failed
            )

    messages.success(request, SUCCESS[operation])
    return redirect(HISTORY, **scope)


@transaction.non_atomic_requests
@handles_patient_information
@never_cache
@login_required
@require_POST
def reveal(request, case_id, dispatch_id, source_id):
    try:
        value = read.reveal_number(request, case_id, dispatch_id, source_id)
    except ObjectDoesNotExist:
        raise Http404 from None
    back = reverse(HISTORY, args=[case_id, dispatch_id])
    if value is None:
        return redirect(reverse("account-confirm-reveal", query={"next": back}))
    return render(
        request,
        "referrals/source_reveal.html",
        {
            "page_title": "Report number",
            "back": f"{back}#original-{source_id}",
            "value": value,
        },
    )
