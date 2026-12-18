"""Staff history, corrections and single-value reveals for outside evidence."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.models import User
from cases.forms import quiet
from cases.models import Case, case_label
from cases.selectors import case_facts
from cases.status import is_closed
from core import access, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view
from custody import selectors as custody
from requisitions.selectors import part_statuses

from . import selectors, services
from .forms import ReceiptCorrectionForm, SourceCorrectionForm
from .models import ReceiptRevision
from .permissions import can_correct, require_corrector
from .presentation import item_row

REVEAL_LABELS = {
    "designation": "Outside part designation",
    "marking": "Received marking",
    "description": "Outside item description",
}


def _error(form, exc):
    if not hasattr(exc, "error_dict"):
        form.add_error(None, exc)
        return
    for name, errors in exc.error_dict.items():
        form.add_error(name if name in form.fields else None, errors)


def _case(reader, pk, *, editing=False):
    case = case_facts(reader, pk, records=True)
    if not case or not case.consultation_workflow or (editing and is_closed(case.status)):
        raise Http404("No such open consultation." if editing else "No such consultation.")
    return case


def _crumbs(case, title, parent=None):
    return [
        ("Cases", reverse("cases:list")),
        (case_label(case.number, case.is_demonstration), reverse("cases:detail", args=[case.pk])),
        *([parent] if parent else []),
        (title, None),
    ]


def _note(request, case, kind, target):
    access.note(request, kind, target=target, patient_id=case.patient_pk)


def _note_case(request, case):
    _note(request, case, AccessKind.RECORD, Case(pk=case.pk))


@handles_patient_information
@never_cache
@login_required
@require_GET
def source_history(request, pk):
    title = "Outside source"
    with one_reading():
        reader = reading_account(request)
        case = _case(reader, pk)
        revisions = list(selectors.source_revisions(reader, pk))
        _note_case(request, case)
        for revision in revisions:
            _note(request, case, AccessKind.HISTORY, revision)
        return render(
            request,
            "consultations/source.html",
            {
                **menu_reading(request, reader),
                "page_title": title,
                "crumbs": _crumbs(case, title),
                "case": case,
                "revisions": revisions,
                "may_correct": can_correct(reader) and not is_closed(case.status),
            },
        )


def _receipt(reader, case, line_pk):
    return get_object_or_404(
        selectors.receipt_lines(reader, case.pk).select_related("received_by", "actor"),
        pk=line_pk,
    )


def _receipt_url(pk, line_pk):
    return reverse("cases:consultation-receipt", args=[pk, line_pk])


@handles_patient_information
@never_cache
@login_required
@require_GET
def receipt_history(request, pk, line_pk):
    title = "Received item"
    with one_reading():
        reader = reading_account(request)
        case = _case(reader, pk)
        line = _receipt(reader, case, line_pk)
        revisions = list(selectors.receipt_revisions(reader, pk, line.pk))
        actors = User.objects.in_bulk({revision["actor_id"] for revision in revisions})
        for revision in revisions:
            revision["actor"] = actors.get(revision["actor_id"])
        statuses = part_statuses(reader, pk)
        item = item_row(
            line, group_rejected=line.part_id in statuses and statuses[line.part_id].rejected
        )
        custody_args = {"case_id": pk, "kind": line.material_kind, "item_id": line.item_id}
        location = custody.history(reader, **custody_args).row.location
        _note_case(request, case)
        _note(request, case, AccessKind.RECORD, line)
        for revision in revisions:
            _note(request, case, AccessKind.HISTORY, ReceiptRevision(pk=revision["pk"]))
        return render(
            request,
            "consultations/receipt.html",
            {
                **menu_reading(request, reader),
                "page_title": title,
                "crumbs": _crumbs(case, title),
                "case": case,
                "line": line,
                "item": item,
                "location": location,
                "custody_url": reverse("custody:history", kwargs=custody_args),
                "revisions": revisions,
                "viewer": may_view(reader),
                "may_correct": can_correct(reader, receipt=True) and not is_closed(case.status),
            },
        )


def _draw_source(request, reader, case, source):
    data = request.POST.copy() if request.method == "POST" else None
    initial = {}
    if data is None:
        initial = {
            "site": source.site_id,
            "ordering_clinician": source.clinician_id,
            "submitter_reference": source.reference,
            "diagnosis": source.diagnosis,
            "shown": selectors.correction_evidence(reader, case.pk),
        }
        try:
            initial["party_shown"] = selectors.party_evidence(
                reader, source.client_id, source.site_id, source.clinician_id
            )
        except ValidationError:
            pass
    elif "review_current" in data:
        data["shown"] = selectors.correction_evidence(reader, case.pk)
        data.pop("party_shown", None)
    elif "show_referrers" in data:
        data.pop("party_shown", None)
    return SourceCorrectionForm(data, user=reader, client_id=source.client_id, initial=initial)


def _source_party(reader, form, source):
    """A changed site or clinician needs a new review of the exact directory choice."""
    key = form.cleaned_data["party_shown"]
    party = selectors.read_party(reader, key) if key else None
    site = form.cleaned_data["site"]
    clinician = form.cleaned_data["ordering_clinician"]
    if (
        party
        and party["client_id"] == source.client_id
        and party["site_id"] == (site.pk if site else None)
        and party["clinician_id"] == clinician.pk
    ):
        return party
    form.data = form.data.copy()
    form.data["party_shown"] = form.party_token(reader, source.client_id)
    form.add_error(None, "Review the selected site and referring pathologist, then save again.")
    form.fields["ordering_clinician"].widget.attrs["autofocus"] = True
    return None


@handles_patient_information
@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def correct_source(request, pk):
    title = "Correct outside source"
    source_url = reverse("cases:consultation-source", args=[pk])
    party = None
    with one_reading():
        reader = reading_account(request)
        require_corrector(reader)
        case = _case(reader, pk, editing=True)
        source = selectors.latest_source(reader, pk)
        form = _draw_source(request, reader, case, source)
        if form.is_bound:
            if "review_current" in form.data or "show_referrers" in form.data:
                quiet(form)
                form.fields["ordering_clinician"].widget.attrs["autofocus"] = True
            elif form.is_valid():
                try:
                    selectors.check_correction(reader, form.cleaned_data["shown"], pk)
                    party = _source_party(reader, form, source)
                except ValidationError as exc:
                    _error(form, exc)
        roles = menu_reading(request, reader)
    if party:
        try:
            services.correct_source(
                actor=reader,
                case_id=pk,
                shown=form.cleaned_data["shown"],
                reason=form.cleaned_data["reason"],
                reference=form.cleaned_data["submitter_reference"],
                diagnosis=form.cleaned_data["diagnosis"],
                party=party,
            )
        except ValidationError as exc:
            _error(form, exc)
        else:
            messages.success(request, "Outside source corrected.")
            return redirect(source_url)
    _note_case(request, case)
    _note(request, case, AccessKind.HISTORY, source)
    return render(
        request,
        "consultations/source_correct.html",
        {
            **roles,
            "page_title": title,
            "crumbs": _crumbs(case, title, ("Outside source", source_url)),
            "case": case,
            "source": source,
            "form": form,
            "cancel_url": source_url,
        },
    )


@handles_patient_information
@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def correct_receipt(request, pk, line_pk):
    title = "Correct received wording"
    item_url = _receipt_url(pk, line_pk)
    with one_reading():
        reader = reading_account(request)
        require_corrector(reader, receipt=True)
        case = _case(reader, pk, editing=True)
        line = _receipt(reader, case, line_pk)
        data = request.POST.copy() if request.method == "POST" else None
        shown = selectors.correction_evidence(reader, pk, line_id=line.pk)
        redraw = data is not None and "review_current" in data
        if redraw:
            data["shown"] = shown
        form = ReceiptCorrectionForm(data, initial={"shown": shown, "unmarked": line.unmarked})
        if redraw:
            quiet(form)
            form.fields["marking"].widget.attrs["autofocus"] = True
        roles = menu_reading(request, reader)
    if data is not None and not redraw and form.is_valid():
        try:
            services.correct_receipt(
                actor=reader,
                case_id=pk,
                line_id=line.pk,
                shown=form.cleaned_data["shown"],
                reason=form.cleaned_data["reason"],
                **form.wording(),
            )
        except ValidationError as exc:
            _error(form, exc)
        else:
            messages.success(request, "Received wording corrected.")
            return redirect(item_url)
    _note_case(request, case)
    _note(request, case, AccessKind.RECORD, line)
    _note(request, case, AccessKind.HISTORY, ReceiptRevision(pk=line.revision_id))
    return render(
        request,
        "consultations/receipt_correct.html",
        {
            **roles,
            "page_title": title,
            "crumbs": _crumbs(case, title, (line.label, item_url)),
            "line": line,
            "form": form,
            "cancel_url": item_url,
        },
    )


@handles_patient_information
@never_cache
@login_required
@require_POST
def reveal_receipt(request, pk, revision_pk, field):
    try:
        words = services.reveal_receipt(
            request=request, case_id=pk, revision_id=revision_pk, field=field
        )
    except ReceiptRevision.DoesNotExist:
        raise Http404("No such received wording.") from None
    if words is None:
        return reveal_confirmation_views.ask(request)
    value = words if words else "Not recorded"
    if request.headers.get("HX-Request"):
        return render(request, "consultations/_revealed.html", {"value": value})
    line_pk = ReceiptRevision.objects.values_list("line_id", flat=True).get(pk=revision_pk)
    title = REVEAL_LABELS[field]
    return render(
        request,
        "consultations/revealed.html",
        {
            "page_title": title,
            "back": _receipt_url(pk, line_pk),
            "value": value,
        },
    )
