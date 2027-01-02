"""Staff send-out records, review pages and single-item returns."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import Lab
from custody.permissions import require_handover
from stations.models import Kind

from . import directory, dispatch, returns, stopping, waiting
from . import dispatch_evidence as evidence
from . import dispatch_selectors as read
from .dispatch_forms import CorrectionForm, NewDispatchForm, ReasonForm, ReturnForm, ReviewForm
from .models import Dispatch, DispatchAction, ReturnOutcome
from .permissions import can_manage_laboratories

DETAIL = "referrals:dispatch-detail"
CHANGES = {
    "correct": (
        DispatchAction.CORRECTED,
        "Correct send-out details",
        "Save correction",
        "Send-out details corrected.",
        CorrectionForm,
        dispatch.correct,
    ),
    "cancel": (
        DispatchAction.CANCELLED,
        "Cancel report request",
        "Cancel report request",
        "Report request cancelled.",
        ReasonForm,
        dispatch.cancel,
    ),
    "void": (
        DispatchAction.VOIDED,
        "Void mistaken send-out",
        "Void send-out",
        "Mistaken send-out voided.",
        ReasonForm,
        dispatch.void,
    ),
    "stop": (
        waiting.STOP,
        "Stop waiting",
        "Stop waiting",
        "Stopped waiting for a report.",
        ReasonForm,
        stopping.stop_waiting,
    ),
}


def _authorize(user, operation):
    require_handover(user, Kind.BLOCK)
    if operation == "stop":
        stopping.require_stopper(user)


def case_panel(user, facts):
    if facts.clinical_workflow:  # it has no blocks or slides to send
        return None
    panel = read.case_panel(user, facts)
    return {
        "case_id": facts.pk,
        "rows": panel.rows,
        "can_send": panel.can_send,
    }


def _read(selector, user, *args):
    try:
        return selector(user, *args)
    except Case.DoesNotExist, Dispatch.DoesNotExist:
        raise Http404 from None


def _context(request, reader, page, title, *, details=False, item=None):
    case_url = reverse("cases:detail", args=[page.case_id])
    crumbs = [
        ("Cases", reverse("cases:list")),
        (page.number, case_url),
    ]
    record_url = reverse(DETAIL, args=[page.case_id, page.row.pk]) if details else ""
    if details and title != page.row.number:
        crumbs.append((page.row.number, record_url))
    crumbs.append((title, None))
    read.note(request, reader, page.case_id)
    return {
        "page_title": title,
        "crumbs": crumbs,
        "case_url": case_url,
        "record_url": record_url,
        "cancel_url": record_url or case_url,
        "case_number": page.number,
        "signed": page.signed,
        "manage_laboratories": can_manage_laboratories(reader),
        "dispatch": page if details else None,
        "line": item,
        **menu_reading(request, reader),
    }


def _wait(reader, page):
    lab = Lab.objects.filter(pk=1).first()
    return waiting.wait_of(reader, page.case_id, page.row.pk, timezone.now(), lab)


def _stale(error):
    return getattr(error, "code", None) == "changed" or error.messages == [directory.STALE]


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            if name == "items" and "identifiers" in form.fields:
                name = "identifiers"
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _same_reading(user, action, case_id, original, current, dispatch_id=None, line_id=None):
    if not current:
        return False
    try:
        before, now = (
            evidence.read(user, action, case_id, dispatch_id, line_id, token)
            for token in (original, current)
        )
    except ValidationError:
        return False
    return before.reading == now.reading and before.handler_id == now.handler_id


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, case_id, dispatch_id):
    with one_reading():
        reader = reading_account(request)
        page = _read(read.detail, reader, case_id, dispatch_id)
        context = _context(request, reader, page, page.row.number, details=True)
        context["wait"] = _wait(reader, page)
    context["has_attempts"] = any(line.attempts for line in page.lines)
    return render(request, "referrals/dispatch_detail.html", context)


@transaction.non_atomic_requests
@sensitive_post_parameters()
@sensitive_variables()
@login_required
@require_http_methods(["GET", "POST"])
def create(request, case_id):
    data = request.POST if request.method == "POST" else None
    selection = problem = None
    if data is not None and "review" in data:
        require_handover(request.user, Kind.BLOCK)
        try:
            selection = ReviewForm(data).selection(request.user, case_id)
            action = data.getlist("action")
            if action not in ([], ["edit"]):
                raise ValidationError("Review the send-out before recording it.")
            if not action:
                saved = dispatch.send(actor=request.user, case_id=case_id, **selection)
                messages.success(request, "Send-out recorded.")
                return redirect(DETAIL, case_id=case_id, dispatch_id=saved.pk)
        except ValidationError as exc:
            problem = exc

    with one_reading():
        reader = reading_account(request)
        page = _read(read.options, reader, case_id)
        context = _context(request, reader, page, "New send-out")
        reviewing = data is not None and "review" not in data
        form = NewDispatchForm(
            data if reviewing else None, options=page, initial={"token": page.token}
        )
        current_labs = {lab.pk: lab for lab in page.laboratories}
        stale = bool(problem and _stale(problem))
        if reviewing:
            selection = form.selection()
            token = data.get("token")
        else:
            token = selection["token"] if selection else None
            if selection:
                form.show_edited(selection)
                if problem and not stale:
                    # Bind the reviewed values so service errors can be placed against the fields.
                    form = NewDispatchForm(_entry_data(form), options=page)
                    _errors(form, problem)

        if (reviewing or token) and not stale:
            stale = not _same_reading(reader, DispatchAction.SENT, case_id, token, page.token)
        if reviewing and selection and not stale:
            lab = current_labs.get(selection["laboratory_revision_id"])
            if lab:
                selected = set(selection["items"])
                return render(
                    request,
                    "referrals/dispatch_review.html",
                    {
                        **context,
                        "form": ReviewForm(
                            initial={"review": ReviewForm.seal(reader, case_id, selection)}
                        ),
                        "selection": selection,
                        "laboratory": lab,
                        "items": [item for item in form.available if item.key in selected],
                    },
                )
            form.add_error("laboratory_revision_id", "Choose an available referral laboratory.")
        return render(
            request,
            "referrals/dispatch_create.html",
            {
                **context,
                "form": form,
                "problem": problem.messages[0] if problem and selection is None else "",
                "stale": stale,
                "no_submit": stale or not current_labs or not form.available,
                "laboratories": page.laboratories,
                "unavailable": [item for item in page.items if item.unavailable],
            },
        )


def _entry_data(form):
    """Use the review's exact values on a failed save and keep individual field errors."""
    return MultiValueDict(
        {
            name: list(value) if isinstance(value, list) else [value]
            for name, value in form.initial.items()
            if name in form.fields
        }
    )


@transaction.non_atomic_requests
@sensitive_post_parameters()
@sensitive_variables()
@login_required
@require_http_methods(["GET", "POST"])
def change(request, case_id, dispatch_id, *, operation):
    action, title, submit, success, form_type, change_request = CHANGES[operation]
    form = problem = None
    scope = {"case_id": case_id, "dispatch_id": dispatch_id}
    if request.method == "POST":
        _authorize(request.user, operation)
        form = form_type(request.POST)
        if form.is_valid():
            try:
                change_request(actor=request.user, **scope, **form.cleaned_data)
                messages.success(request, success)
                return redirect(DETAIL, **scope)
            except Dispatch.DoesNotExist:
                raise Http404 from None
            except ValidationError as exc:
                problem = exc
                if not _stale(exc):
                    _errors(form, exc)

    with one_reading():
        reader = reading_account(request)
        _authorize(reader, operation)
        page = _read(read.detail, reader, case_id, dispatch_id)
        context = _context(request, reader, page, title, details=True)
        source = _wait(reader, page) if operation == "stop" else page
        token = getattr(source, f"{operation}_token")
        if form is None and token:
            initial = {name: getattr(page.current, name) for name in dispatch.DETAILS}
            form = form_type(initial=initial | {"token": token})
            stale = False
        else:
            stale = bool(
                form
                and (
                    (problem and _stale(problem))
                    or not _same_reading(
                        reader, action, case_id, form.data.get("token"), token, dispatch_id
                    )
                )
            )
    return render(
        request,
        "referrals/dispatch_change.html",
        {
            **context,
            "operation": operation,
            "form": form,
            "submit_label": submit,
            "stale": stale,
            "no_submit": stale or not token,
            "blocked": not token,
        },
    )


@transaction.non_atomic_requests
@sensitive_post_parameters()
@sensitive_variables()
@login_required
@require_http_methods(["GET", "POST"])
def return_item(request, case_id, dispatch_id, line_id):
    form = attempt = problem = None
    scope = {"case_id": case_id, "dispatch_id": dispatch_id}
    if request.method == "POST":
        require_handover(request.user, Kind.BLOCK)
        form = ReturnForm(request.POST)
        if form.is_valid():
            try:
                attempt = returns.scan(
                    actor=request.user, line_id=line_id, **scope, **form.cleaned_data
                )
                if attempt.outcome == ReturnOutcome.MATCHED:
                    messages.success(request, "Item returned.")
                    return redirect(DETAIL, **scope)
            except Case.DoesNotExist, Dispatch.DoesNotExist:
                raise Http404 from None
            except ValidationError as exc:
                problem = exc
                if not _stale(exc):
                    _errors(form, exc)

    with one_reading():
        reader = reading_account(request)
        require_handover(reader, Kind.BLOCK)
        page = _read(read.detail, reader, case_id, dispatch_id)
        line = next((row for row in page.lines if row.pk == line_id), None)
        if line is None:
            raise Http404
        require_handover(reader, line.kind)
        context = _context(request, reader, page, "Record return", details=True, item=line)
        stale = bool(
            form
            and not attempt
            and (
                (problem and _stale(problem))
                or not _same_reading(
                    reader,
                    "return",
                    case_id,
                    form.data.get("token"),
                    line.return_token,
                    dispatch_id,
                    line_id,
                )
            )
        )
        if attempt:
            place = form.cleaned_data["location_revision_id"]
            if place not in {p.pk for p in page.locations}:
                place = None
            form = ReturnForm(initial={"token": line.return_token, "location_revision_id": place})
            if place:
                form.fields["identifier"].widget.attrs.update(
                    autofocus=True,
                    **{
                        "aria-invalid": "true",
                        "aria-describedby": "return-result id_identifier_helptext",
                    },
                )
        elif form is None and line.return_token:
            form = ReturnForm(initial={"token": line.return_token})
        if form:
            form.show_locations(page.locations)
    return render(
        request,
        "referrals/dispatch_return.html",
        {
            **context,
            "form": form,
            "mismatch": bool(attempt),
            "stale": stale,
            "no_submit": stale or not line.return_token or not page.locations,
        },
    )
