"""Enter, review and sign an addendum to the report version selected by the pathologist."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD
from cases.models import Case
from cases.selectors import readable_cases
from cases.status import with_status
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information

from .forms import FACTOR_FIELDS, AddendumDraftForm, AddendumReviewForm, errors_of, factor_error
from .models import ReportVersion
from .selectors import version_facts
from .services import ADDENDUM_CHANGED, can_add_addendum, preview_addendum, sign_addendum
from .stage import SIGNED_OUT
from .views import _call_log_url, _case_url, _section


@one_reading()
def _reading(request, number):
    """The case, exact target and source of shared findings in the same staff reading."""
    reader = reading_account(request)
    if not can_add_addendum(reader):
        raise PermissionDenied(
            "Adding an addendum needs the Pathologist role and Can sign out cases."
        )
    try:
        target = version_facts(reader, number).restricted()
        source = (
            target
            if target.number == target.latest_source_number
            else version_facts(reader, target.latest_source_number).restricted()
        )
        patient_id = (
            with_status(readable_cases(reader))
            .filter(pk=target.case_pk, status=SIGNED_OUT)
            .values_list("patient_id", flat=True)
            .get()
        )
    except (Case.DoesNotExist, ReportVersion.DoesNotExist) as exc:
        raise Http404("No such signed report version.") from exc
    cancel = reverse("reports:version", args=[target.number])
    context = {
        "page_title": "Add addendum",
        "crumbs": [
            _section(reader),
            (target.case_number, _case_url(target.case_pk)),
            (target.number, cancel),
            ("Add addendum", None),
        ],
        "target": target,
        "source": source,
        "cancel_url": cancel,
        "call_log_url": _call_log_url(reader, target.case_pk),
        **menu_reading(request, reader),
    }
    return reader, context, patient_id


def _review_form(preview, refusal=None):
    """Carry only the reviewed narrative and evidence. Draw the factors empty on every answer."""
    return AddendumReviewForm.review(
        preview, refusal=refusal, text=preview.text, results=preview.results
    )


def _draft_form(text, results, refusal=None):
    form = AddendumDraftForm({"step": "preview", "text": text, "results": results})
    if refusal is not None:
        for field, errors in errors_of(refusal):
            if field in FACTOR_FIELDS:
                field = None
            for error in errors:
                if error not in form.errors.get(field or "__all__", ()):
                    form.add_error(field if field in form.fields else None, error)
    return form


def _preview(reader, target, text, results):
    return preview_addendum(reader, target.case_pk, target.pk, text=text, results=results)


def _retry_review(refusal, reader, target, text, results, seen):
    """Keep a refused confirmation only if all its evidence still agrees with this reading."""
    if not factor_error(refusal) and getattr(refusal, "code", None) not in {
        "limit",
        "not_rendered",
    }:
        return None
    try:
        checked = _preview(reader, target, text, results)
    except ValidationError:
        return None
    # Confirmations never put different evidence on the page. Text and destinations must
    # be reviewed by selecting Review addendum again if anything changed.
    return checked if constant_time_compare(seen, checked.seen) else None


def _note_reading(request, context, patient_id):
    case_id = context["target"].case_pk
    access.note(request, AccessKind.RECORD, target=Case(pk=case_id), patient_id=patient_id)
    for key in ("target", "source"):
        access.note(
            request,
            AccessKind.RECORD,
            target=ReportVersion(pk=context[key].pk),
            patient_id=patient_id,
        )


@handles_patient_information
@never_cache
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def add_addendum(request, number):
    posted = request.method == "POST"
    step = request.POST.get("step", "") if posted else ""
    text = request.POST.get("text", "") if posted else ""
    results = request.POST.get("results", "") if posted else ""
    confirming = step == "confirm" and request.POST.get("edit") != "1"
    preview = None
    reader, context, patient_id = _reading(request, number)
    target = context["target"]
    form = _draft_form(text, results) if posted else AddendumDraftForm()
    if target.replaced_by_number:
        form = None
    elif step == "preview" and form.is_valid():
        try:
            preview = _preview(
                reader, target, form.cleaned_data["text"], form.cleaned_data["results"]
            )
        except ValidationError as refusal:
            reader, context, patient_id = _reading(request, number)
            form = _draft_form(text, results, refusal)
        else:
            form = _review_form(preview)
    elif posted and step not in {"preview", "confirm"}:
        form = _draft_form(text, results, ValidationError(ADDENDUM_CHANGED))
    elif confirming:
        seen = request.POST.get("seen", "")
        try:
            made = sign_addendum(
                actor=request.user,
                case_id=target.case_pk,
                target_id=target.pk,
                text=text,
                results=results,
                password=request.POST.get(PASSWORD_FIELD, ""),
                otp=request.POST.get(CODE_FIELD) or None,
                seen=seen,
            )
        except ValidationError as refusal:
            reader, context, patient_id = _reading(request, number)
            preview = _retry_review(refusal, reader, context["target"], text, results, seen)
            if preview is not None:
                form = _review_form(preview, refusal)
            else:
                if factor_error(refusal):
                    refusal = ValidationError(ADDENDUM_CHANGED)
                form = _draft_form(text, results, refusal)
        else:
            _note_reading(request, context, patient_id)
            messages.success(request, f"Addendum {made.number} is issued.")
            return redirect("reports:version", number=made.number)

    if preview is not None and preview.source_id != context["source"].pk:
        # A correction landed between the page reading and the separate protected preview.
        reader, context, patient_id = _reading(request, number)
        form = _draft_form(text, results, ValidationError(ADDENDUM_CHANGED))
        preview = None
    _note_reading(request, context, patient_id)
    context.update(form=form, preview=preview)
    return render(request, "reports/addendum.html", context)
