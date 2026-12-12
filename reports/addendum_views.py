"""Enter, review and sign an addendum to the report version selected by the pathologist."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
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

from .forms import AddendumDraftForm, AddendumReviewForm
from .models import ReportVersion, version_number
from .selectors import version_facts
from .services import ADDENDUM_CHANGED, can_add_addendum, preview_addendum, sign_addendum
from .stage import SIGNED_OUT
from .views import FACTOR_FIELDS, _case_url, _section


def _reading(request, number):
    """The case, exact target and original signature as the same staff reading sees them."""
    reader = reading_account(request)
    if not can_add_addendum(reader):
        raise PermissionDenied(
            "Adding an addendum needs the Pathologist role and Can sign out cases."
        )
    try:
        target = version_facts(reader, number).restricted()
        original = (
            target
            if target.sequence == 1
            else version_facts(reader, version_number(target.case_number, 1)).restricted()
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
        "original": original,
        "cancel_url": cancel,
        **menu_reading(request, reader),
    }
    return reader, context, patient_id


def _review_form(preview, refusal=None):
    """Carry only the reviewed narrative and evidence. Draw the factors empty on every answer."""
    form = AddendumReviewForm(
        initial={
            "seen": preview.seen,
            "text": preview.text,
            "results": preview.results,
        },
        asks_code=preview.asks_code,
    )
    if refusal is not None:
        form._errors = ErrorDict()
        form.cleaned_data = {}
        for field, errors in _errors(refusal):
            field = FACTOR_FIELDS.get(field)
            for error in errors:
                form.add_error(field if field in form.fields else None, error)
    return form


def _errors(refusal):
    if hasattr(refusal, "message_dict"):
        return refusal.message_dict.items()
    return [(None, refusal.messages)]


def _draft_form(text, results, refusal=None):
    form = AddendumDraftForm({"step": "preview", "text": text, "results": results})
    if refusal is not None:
        for field, errors in _errors(refusal):
            if field in FACTOR_FIELDS:
                field = None
            for error in errors:
                if error not in form.errors.get(field or "__all__", ()):
                    form.add_error(field if field in form.fields else None, error)
    return form


def _preview(reader, target, text, results):
    return preview_addendum(reader, target.case_pk, target.pk, text=text, results=results)


def _factor_error(refusal):
    return hasattr(refusal, "error_dict") and set(refusal.error_dict) <= set(FACTOR_FIELDS)


def _retry_review(refusal, reader, target, text, results, seen):
    """Keep a refused confirmation only if all its evidence still agrees with this reading."""
    if not _factor_error(refusal) and getattr(refusal, "code", None) not in {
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
    for key in ("target", "original"):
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
    with one_reading():
        reader, context, patient_id = _reading(request, number)
        target = context["target"]
        form = _draft_form(text, results) if posted else AddendumDraftForm()
        if step == "preview" and form.is_valid():
            try:
                preview = _preview(
                    reader, target, form.cleaned_data["text"], form.cleaned_data["results"]
                )
            except ValidationError as refusal:
                form = _draft_form(text, results, refusal)
            else:
                form = _review_form(preview)
        elif posted and step not in {"preview", "confirm"}:
            form = _draft_form(text, results, ValidationError(ADDENDUM_CHANGED))

    if confirming:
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
            with one_reading():
                reader, context, patient_id = _reading(request, number)
                preview = _retry_review(refusal, reader, context["target"], text, results, seen)
            if preview is not None:
                form = _review_form(preview, refusal)
            else:
                if _factor_error(refusal):
                    refusal = ValidationError(ADDENDUM_CHANGED)
                form = _draft_form(text, results, refusal)
        else:
            _note_reading(request, context, patient_id)
            messages.success(request, f"Addendum {made.number} is issued.")
            return redirect("reports:version", number=made.number)

    _note_reading(request, context, patient_id)
    context.update(form=form, preview=preview)
    return render(request, "reports/addendum.html", context)
