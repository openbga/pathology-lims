"""Scoped worklists, comparison history, and the handoff to report amendments."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_http_methods, require_safe

from cases.days import laboratory_zone
from cases.models import Case
from catalog.selectors import ahead_of_default
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.signoffs import name_of
from histology.forms import AHEAD
from reports.models import AmendmentCategory, AmendmentDraft, ReportVersion
from reports.selectors import may_read_content

from .correlation import record_review
from .correlation_forms import NEEDS_AMENDMENT_AUTHORITY, CorrelationActionForm
from .correlation_selectors import correlation_rows, review, trigger
from .models import CorrelationKind
from .permissions import can_correlate
from .queues import ScreeningFilter, queue_location

QUEUE = "cytology:correlation"
TRIGGER = "cytology:correlation-trigger"
DETAIL = "cytology:correlation-review"
ACTION = "cytology:correlation-action"
TITLE = "Correlations and look-back reviews"
QUEUES = {"open": "Open", "all": "All"}
STALE = "This review or its report evidence changed. Return to the review and reopen the action."
UNAVAILABLE = "This pair is no longer current. Earlier decisions are available in its history."
MISSING = "This review is unavailable. Check Open for current reviews."
COLUMNS = {
    "number": "trigger_number",
    "priority": ("priority__position", "signed_at"),
    "signed": "signed_at",
}
OPEN_COLUMNS = {**COLUMNS, "peer": "peer_number", "kind": "kind"}
ALL_COLUMNS = {**COLUMNS, "state": "current"}


def _queue_url(queue):
    return reverse(QUEUE, query={"queue": queue})


def _ahead(rows, cleaned):
    return rows.filter(ahead_of_default("priority")) if cleaned.get("ahead") == AHEAD else rows


@transaction.non_atomic_requests
@require_safe
@login_required
def correlation_queue(request):
    with one_reading():
        reader = reading_account(request)
        queues = request.GET.getlist("queue")
        if len(queues) > 1 or (queues and queues[0] not in QUEUES):
            if not can_correlate(reader):
                raise PermissionDenied
            return HttpResponseBadRequest("Choose a correlation queue.")
        queue = queues[0] if queues else "open"
        rows = correlation_rows(reader, queue).values(
            "pk",
            "trigger_id",
            "trigger_case_id",
            "trigger_number",
            "trigger_version",
            "trigger_demonstration",
            "signed_at",
            "current",
            "peer_id",
            "peer_case_id",
            "peer_number",
            "peer_demonstration",
            "kind",
            "is_demonstration",
            priority_name=F("priority__name"),
        )
        return list_response(
            request,
            queryset=rows,
            form_class=ScreeningFilter,
            search_fields=("trigger_number", "peer_number"),
            filter_fields={"priority": "priority"},
            refine=_ahead,
            columns=OPEN_COLUMNS if queue == "open" else ALL_COLUMNS,
            default_sort="signed",
            template="cytology/correlation.html",
            title=TITLE,
            placeholder="Case number",
            inline=("priority", "ahead"),
            extra={
                **menu_reading(request, reader),
                "laboratory_zone": laboratory_zone(),
                "queue": queue,
                "queues": [
                    {"label": label, "url": _queue_url(name), "current": name == queue}
                    for name, label in QUEUES.items()
                ],
                "grid": f"cytology.correlation.{queue}",
                "clear_url": _queue_url(queue),
                "hidden": queue_location(request, queue=queue),
            },
        )


def _note_case(request, side, kind=AccessKind.RECORD, *, patient_id=None):
    access.note(
        request, kind, target=Case(pk=side.case_id), patient_id=patient_id or side.patient_id
    )


def _note_versions(request, patient_id, *versions):
    for version in versions:
        if version is not None:
            access.note(
                request,
                AccessKind.RECORD,
                target=ReportVersion(pk=version.pk),
                patient_id=patient_id,
            )


def _note_draft(request, side, draft_id):
    access.note(
        request,
        AccessKind.RECORD,
        target=AmendmentDraft(pk=draft_id),
        patient_id=side.patient_id,
    )


def _context(request, reader, title, crumbs):
    return {
        **menu_reading(request, reader),
        "page_title": title,
        "crumbs": [(TITLE, _queue_url("all")), *crumbs, (title, None)],
        "may_read_reports": may_read_content(reader),
        "laboratory_zone": laboratory_zone(),
    }


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def correlation_trigger(request, trigger_id):
    with one_reading():
        reader = reading_account(request)
        reading = trigger(reader, trigger_id)
        if reading is None:
            raise Http404("No such correlation record.")
        side = reading.trigger
        _note_case(request, side)
        _note_versions(request, side.patient_id, side.origin, side.source, side.latest)
        context = _context(request, reader, side.number, [])
        return render(
            request,
            "cytology/correlation_trigger.html",
            {
                **context,
                "reading": reading,
                "histology": tuple(
                    row
                    for row in reading.peers
                    if row.current and row.kind == CorrelationKind.HISTOLOGY
                ),
                "lookback": tuple(
                    row
                    for row in reading.peers
                    if row.current and row.kind == CorrelationKind.LOOKBACK
                ),
                "retired": tuple(row for row in reading.peers if not row.current),
            },
        )


def _read_pair(request, trigger_id, peer_id):
    reader = reading_account(request)
    return reader, review(reader, trigger_id, peer_id)


def _missing_review(request, reader):
    """Give the same way back for every missing pair without confirming it ever existed."""
    queue_url = _queue_url("open")
    if request.headers.get("X-VR-Form") == "1":
        messages.warning(request, MISSING)
        return HttpResponse(status=404, headers={"HX-Redirect": queue_url})
    return render(
        request,
        "cytology/correlation_action.html",
        {
            **_context(request, reader, "Review unavailable", []),
            "blocked": MISSING,
            "queue_url": queue_url,
        },
        status=404,
    )


def _pair_context(request, reader, reading, *, action=False):
    pair = [reading.trigger.origin.pk, reading.peer.origin.pk]
    title = (
        "Histology correlation" if reading.kind == CorrelationKind.HISTOLOGY else reading.kind.label
    )
    crumbs = [(reading.trigger.number, reverse(TRIGGER, args=pair[:1]))]
    detail_url = reverse(DETAIL, args=pair)
    action_label = "Correct review" if reading.head else "Record review"
    if action:
        crumbs.append((title, detail_url))
    return {
        **_context(request, reader, action_label if action else title, crumbs),
        "reading": reading,
        "detail_url": detail_url,
        "action_url": reverse(ACTION, args=pair),
        "action_label": action_label,
        "histology": reading.kind == CorrelationKind.HISTOLOGY,
    }


def _note_history(request, reading):
    for entry in reading.history:
        _note_case(
            request, reading.trigger, AccessKind.HISTORY, patient_id=entry.trigger_patient_id
        )
        _note_case(request, reading.peer, AccessKind.HISTORY, patient_id=entry.peer_patient_id)
        _note_versions(request, entry.trigger_patient_id, entry.trigger_source)
        _note_versions(request, entry.peer_patient_id, entry.peer_source)
        if entry.target:
            patient_id = (
                entry.trigger_patient_id
                if entry.target.pk == entry.trigger_source.pk
                else entry.peer_patient_id
            )
            _note_versions(request, patient_id, entry.target, entry.issued, entry.replacement)


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def correlation_review(request, trigger_id, peer_id):
    with one_reading():
        reader, reading = _read_pair(request, trigger_id, peer_id)
        if reading is None:
            return _missing_review(request, reader)
        active_targets = {
            entry.draft_id
            for entry in reading.history
            if entry.draft_id and not (entry.issued or entry.replacement)
        }
        drafts = []
        blocked_reports = []
        for side in (reading.trigger, reading.peer):
            _note_case(request, side)
            _note_versions(request, side.patient_id, side.origin, side.source, side.latest)
            if side.draft_id in active_targets:
                if side.amendment_blocked:
                    blocked_reports.append(side.source.number)
                    continue
                _note_draft(request, side, side.draft_id)
                drafts.append(side.source)
        _note_history(request, reading)
        return render(
            request,
            "cytology/correlation_review.html",
            {
                **_pair_context(request, reader, reading),
                "drafts": drafts,
                "blocked_reports": blocked_reports,
            },
        )


def _action_form(reading, data=None):
    if not reading.current or not reading.evidence:
        return None
    categories = (
        AmendmentCategory.objects.filter(is_active=True).values_list(
            "pk", "revision", "name", "code"
        )
        if reading.can_amend
        else ()
    )
    return CorrelationActionForm(data, reading=reading, categories=categories)


def _matches(data, evidence):
    tokens = data.getlist("evidence")
    return bool(
        evidence
        and len(tokens) == 1
        and len(tokens[0]) == 64
        and constant_time_compare(tokens[0], evidence)
    )


def _exclusive_fields(request, form):
    required_keys = {
        name
        for name, field in form.fields.items()
        if not isinstance(field.widget, forms.CheckboxInput)
    }
    return (
        not request.FILES
        and required_keys <= request.POST.keys()
        and all(
            len(values) == 1 and (name in form.fields or name == "csrfmiddlewaretoken")
            for name, values in request.POST.lists()
        )
    )


def _render_action(request, reader, reading, form, *, blocked="", status=200):
    if form is not None:
        for side in (reading.trigger, reading.peer):
            _note_case(request, side)
            _note_versions(request, side.patient_id, side.source)
        for side in form.targets.values():
            if side.draft_id:
                _note_draft(request, side, side.draft_id)
    return render(
        request,
        "cytology/correlation_action.html",
        {
            **_pair_context(request, reader, reading, action=True),
            "form": form,
            "blocked": blocked,
            "amendment_authority": NEEDS_AMENDMENT_AUTHORITY,
            "recorder": name_of(reader),
        },
        status=status,
    )


def _refused(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _save(request, reader, form, trigger_id, peer_id):
    values = form.selection()
    made = record_review(actor=reader, trigger_id=trigger_id, peer_id=peer_id, **values)
    messages.success(request, "Review corrected." if form.reading.head else "Review recorded.")
    if made.draft_id:
        side = form.targets[values["target_id"]]
        _note_case(request, side)
        _note_versions(request, side.patient_id, side.source)
        _note_draft(request, side, made.draft_id)
        return redirect("reports:amend", number=side.source.number)
    return redirect(DETAIL, trigger_id=trigger_id, peer_id=peer_id)


def _handle_action(request, trigger_id, peer_id):
    data = request.POST if request.method == "POST" else None
    with one_reading():
        reader, reading = _read_pair(request, trigger_id, peer_id)
        if reading is None:
            return _missing_review(request, reader)
        form = _action_form(reading, data)
        if data is None:
            return _render_action(
                request, reader, reading, form, blocked=UNAVAILABLE if form is None else ""
            )
        matches = bool(
            form and _matches(data, reading.evidence) and _exclusive_fields(request, form)
        )
        valid = matches and form.is_valid()

    error = None
    if valid:
        try:
            return _save(request, reader, form, trigger_id, peer_id)
        except ValidationError as refusal:
            error = refusal

    with one_reading():
        reader, reading = _read_pair(request, trigger_id, peer_id)
        if reading is None:
            return _missing_review(request, reader)
        if (
            not matches
            or not _matches(data, reading.evidence)
            or getattr(error, "code", None) == "stale"
        ):
            return _render_action(request, reader, reading, None, blocked=STALE, status=409)
        if error:
            _refused(form, error)
        return _render_action(request, reader, reading, form)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def correlation_action(request, trigger_id, peer_id):
    try:
        return _handle_action(request, trigger_id, peer_id)
    except PermissionDenied:
        if request.headers.get("X-VR-Form") == "1":
            return HttpResponse(status=403, headers={"HX-Redirect": request.path})
        raise
