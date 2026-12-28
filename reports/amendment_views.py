"""Correct an exact signed issue without reopening the case or reading its live details.

The page reading covers only the signed case, version links and menu. Each editor,
review, save and confirmation runs in its own transaction. Only the protected
editor and review can return the author's proposed identifying values.
"""

from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD
from cases.models import Case
from cases.selectors import readable_cases
from cases.status import with_status
from core import access, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from . import amendments, clinical_fields, referrals
from .amendment_fields import BAD_SELECTION, findings
from .amendment_forms import (
    CORRECT_PRINTED_CALL_LOG,
    AmendmentForm,
    AmendmentReviewForm,
    identity_entries,
    replacement_label,
    selected_category,
)
from .forms import REMOTE_SITE_FIELD, sign_field_error
from .models import PRINTED_CALL_LOG, AmendmentCategory, AmendmentDraft, ReportVersion
from .selectors import VersionFacts, version_additions, version_facts
from .stage import SIGNED_OUT
from .views import _call_log_url, _case_crumbs

STALE = "The draft or its source changed. Nothing was saved. Check the current draft below."
SITE_AGAIN = "When you review the amendment again, choose where you reviewed it again as well."
CONFIRM_FIELDS = {
    "csrfmiddlewaretoken",
    "step",
    "revision",
    "seen",
    REMOTE_SITE_FIELD,
    PASSWORD_FIELD,
    CODE_FIELD,
}


@dataclass(repr=False)
class _Page:
    target: VersionFacts
    source: VersionFacts
    addition: str | None
    draft_id: int | None
    patient_id: int
    categories: list
    context: dict

    def note(self, request, *, revealed=False):
        targets = [
            Case(pk=self.target.case_pk),
            ReportVersion(pk=self.target.pk),
            ReportVersion(pk=self.source.pk),
        ]
        if self.draft_id:
            draft = AmendmentDraft(pk=self.draft_id)
            targets.append(draft)
            if revealed:
                access.note(request, AccessKind.REVEALED, target=draft, patient_id=self.patient_id)
        for target in targets:
            access.note(request, AccessKind.RECORD, target=target, patient_id=self.patient_id)
        if self.context["referral_link"]:
            access.note(request, AccessKind.HISTORY, target=targets[0], patient_id=self.patient_id)


@one_reading()
def _reading(request, number):
    reader = reading_account(request)
    if not amendments.can_amend(reader):
        raise PermissionDenied(amendments.NOT_ALLOWED)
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
    referral_link = referrals.version_link(reader, target.case_pk, target.pk)
    referral_review_blocked = bool(
        referral_link and referral_link.review_required and not referral_link.can_amend
    )
    draft_id = None
    if not referral_review_blocked:
        draft_id = (
            AmendmentDraft.objects.filter(target_id=target.pk, opened_by=reader)
            .values_list("pk", flat=True)
            .first()
        )
    categories = [
        (selected_category(pk, revision), f"{name} ({code})")
        for pk, revision, name, code in AmendmentCategory.objects.filter(
            is_active=True
        ).values_list("pk", "revision", "name", "code")
    ]
    cancel = reverse("reports:version", args=[number])
    context = {
        "page_title": "Amend report",
        "crumbs": [
            *_case_crumbs(reader, target.case_pk, target.case_number),
            (number, cancel),
            ("Amend report", None),
        ],
        "cancel_url": cancel,
        "amend_url": reverse("reports:amend", args=[number]),
        "call_log_url": _call_log_url(reader, target.case_pk),
        "may_identify": may_view(reader),
        "referral_link": referral_link,
        "referral_review_blocked": referral_review_blocked,
        **menu_reading(request, reader),
    }
    addition, _ = version_additions(reader, target)
    return _Page(target, source, addition, draft_id, patient_id, categories, context)


@sensitive_variables()
def _show(request, page, *, form=None, editor=None, preview=None, problem="", unsaved=()):
    showing_identity = (
        preview.has_identity
        if preview
        else bool(editor and any(field.identity for field in editor.fields))
    )
    page.note(request, revealed=showing_identity)
    unavailable_findings = []
    unavailable_consultations = []
    unavailable_results = []
    if editor:
        for field in editor.fields:
            if field.unavailable(editor.values):
                if field.intraoperative:
                    unavailable_consultations.append(field.label)
                elif field.result:
                    unavailable_results.append(field.label)
                else:
                    unavailable_findings.append(field.label)
    changes = []
    if preview:
        # JSON object order is not document order. Use the verified frozen group order.
        changes = [
            (field.label, replacement_label(field, preview.values[field.key]))
            for field in editor.fields
            if field.key in preview.values
            and field.key != referrals.SUMMARY
            and not field.result  # shown with the lines each one replaces
        ]
        if preview.correct_call_log:
            summary = "Replacement shown below" if preview.call_log else "Removed from this issue"
            changes.append((PRINTED_CALL_LOG, summary))
    return render(
        request,
        "reports/amend.html",
        {
            **page.context,
            "target": page.target,
            "source": page.source,
            "addition": page.addition,
            "has_categories": bool(page.categories),
            "editor": editor,
            "form": form,
            "preview": preview,
            "changes": changes,
            "unsaved": unsaved,
            "date_changed": preview and "collected_on" in preview.values,
            "adequacy_changed": preview
            and any(key.startswith("adequacy:") for key in preview.values),
            "findings_changed": preview and findings(preview.values),
            "consultations_changed": preview
            and any(
                field.intraoperative and field.key in preview.values for field in editor.fields
            ),
            "corrected_results": [
                correction
                for correction in preview.corrections
                if correction.key in clinical_fields.chosen(preview.values)
            ]
            if preview
            else [],
            "uncorrected_results": [
                correction.label
                for correction in preview.corrections
                if correction.key not in clinical_fields.chosen(preview.values)
            ]
            if preview
            else [],
            "showing_identity": showing_identity,
            "unavailable_results": unavailable_results,
            "unavailable_findings": unavailable_findings,
            "unavailable_consultations": unavailable_consultations,
            "can_review": editor
            and editor.changes
            and not (unavailable_findings or unavailable_consultations or unavailable_results)
            and not (editor.category_changed or editor.source_changed or editor.referral_changed)
            and (not editor.referral_required or editor.referral_selected),
            "problem": problem,
        },
        status=403 if page.context["referral_review_blocked"] and request.method == "POST" else 200,
    )


def _open(request, page):
    form = AmendmentForm(
        request.POST if request.method == "POST" else None, categories=page.categories
    )
    if form.is_valid():
        try:
            draft = amendments.open_amendment(
                actor=request.user,
                case_id=page.target.case_pk,
                target_id=page.target.pk,
                **form.selection(),
            )
        except ValidationError as refusal:
            page = _reading(request, page.target.number)
            if page.target.replaced_by_number or page.context["referral_review_blocked"]:
                return _show(request, page)
            form = AmendmentForm(request.POST, categories=page.categories)
            form.refused(refusal)
        else:
            page.draft_id = draft.pk
            page.note(request)
            return redirect(page.context["amend_url"])
    return _show(request, page, form=form)


def _editor(request, page, *, identity):
    return amendments.amendment_editor(
        request.user, page.target.case_pk, page.target.pk, identity=identity
    )


@sensitive_variables()
def _review(request, page, editor, refusal=None):
    preview = amendments.preview_amendment(
        request.user, page.target.case_pk, page.target.pk, expected_revision=editor.revision
    )
    if preview.source_id != page.source.pk or (
        preview.referral and preview.referral != editor.referral
    ):
        raise ValidationError(amendments.CHANGED, code="changed")
    if refusal is not None and not constant_time_compare(
        request.POST.get("seen", ""), preview.seen
    ):
        raise ValidationError(amendments.CHANGED, code="changed")
    form = AmendmentReviewForm.review(
        preview,
        revision=preview.revision,
        refusal=refusal,
        remote_site=request.POST.get(REMOTE_SITE_FIELD, "") if refusal is not None else "",
    )
    return _show(request, page, form=form, editor=editor, preview=preview)


@sensitive_variables()
def _confirm(request, page, editor):
    post = request.POST
    if post.keys() - CONFIRM_FIELDS or post.get("revision") != str(editor.revision):
        raise ValidationError(amendments.CHANGED, code="changed")
    if any(field.intraoperative and field.key in editor.values for field in editor.fields):
        # Refuse a changed consultation review before asking the signing service to verify factors.
        preview = amendments.preview_amendment(
            request.user, page.target.case_pk, page.target.pk, expected_revision=editor.revision
        )
        if not constant_time_compare(post.get("seen", ""), preview.seen):
            raise ValidationError(amendments.CHANGED, code="changed")
    issued = amendments.sign_amendment(
        actor=request.user,
        case_id=page.target.case_pk,
        target_id=page.target.pk,
        expected_revision=editor.revision,
        password=post.get(PASSWORD_FIELD, ""),
        otp=post.get(CODE_FIELD) or None,
        seen=post.get("seen", ""),
        remote_site=post.get(REMOTE_SITE_FIELD),
    )
    page.note(request)
    messages.success(request, f"Amended report {issued.number} replaces {page.target.number}.")
    return redirect("reports:version", number=issued.number)


@sensitive_variables()
def _edit(request, page, editor, step, refusal=None):
    post = request.POST
    data = post if step in {"save", "identity", "preview", "outputs"} else None
    group = post.get("current_group") if data is not None else request.GET.get("outputs")
    form = AmendmentForm(data, categories=page.categories, editor=editor, group=group)
    if data is not None and (
        post.get("draft") != str(editor.draft_id)
        or post.get("revision") != str(editor.revision)
        or post.get("source") != str(editor.source_id)
        or post.get("current_group") != form.marker_group
    ):
        # Do not put stale entries on a fresh revision. Keep only visible, authorized
        # replacement fields for comparison and never return posted hidden values.
        unsaved = [
            (field.label, replacement_label(field, post.get(field.key, "")) or "Clear")
            for field in editor.fields
            if field.key in form.fields and (post.get(field.key) or post.get(f"clear_{field.key}"))
        ]
        if post.get("reason"):
            unsaved.insert(0, ("Reason", post["reason"]))
        checked = form["correct_call_log"].value()
        if checked or editor.correct_call_log:
            unsaved.append((CORRECT_PRINTED_CALL_LOG, "Selected" if checked else "Cleared"))
        return _show(
            request,
            page,
            editor=editor,
            problem=STALE,
            unsaved=unsaved,
            form=AmendmentForm(categories=page.categories, editor=editor, group=form.marker_group),
        )
    if refusal is not None:
        if data is not None:
            form.refused(refusal)
            return _show(request, page, editor=editor, form=form)
        return _show(request, page, editor=editor, form=form, problem=" ".join(refusal.messages))
    if step == "confirm":
        return _confirm(request, page, editor)
    if step in {"save", "preview", "outputs"} and form.is_valid():
        if step == "outputs":
            form = form.switch_outputs(page.categories)
        elif step == "preview":
            if form.matches_save():
                return _review(request, page, editor)
            form.add_error(None, "Save your changes before reviewing this amendment.")
        else:
            revision = amendments.save_amendment(
                actor=request.user,
                case_id=page.target.case_pk,
                target_id=page.target.pk,
                expected_revision=editor.revision,
                source_id=editor.source_id,
                values=form.cleaned_data["values"],
                correct_call_log=form.cleaned_data["correct_call_log"],
                referral_token=form.cleaned_data.get("referral_token", ""),
                **form.selection(),
            )
            page.note(request)
            messages.success(request, f"Draft revision {revision.revision} saved.")
            if form.marker_group:
                return redirect(
                    reverse(
                        "reports:amend",
                        args=[page.target.number],
                        query={"outputs": form.marker_group},
                    )
                )
            return redirect(page.context["amend_url"])
    if (
        data is not None
        and (form.errors or step == "outputs")
        and any(field.identity for field in editor.fields)
    ):
        # Local errors and group switches did not pass through save_amendment. Recheck the held
        # grant and confirmation before giving any protected input back to the browser.
        if _editor(request, page, identity=True) != editor:
            raise ValidationError(amendments.CHANGED, code="changed")
    return _show(request, page, editor=editor, form=form)


@sensitive_variables()
def _draft(request, page, step):
    identity = step == "identity" or identity_entries(request.POST)
    try:
        editor = _editor(request, page, identity=identity)
        if editor.referral_required and not editor.referral:
            page = _reading(request, page.target.number)
            if page.target.replaced_by_number or page.context["referral_review_blocked"]:
                return _show(request, page)
        if editor.source_id != page.source.pk:
            raise ValidationError(amendments.CHANGED, code="changed")
        return _edit(request, page, editor, step)
    except ValidationError as exc:
        refusal = exc
    # Read again after a refusal, including a protected read before redisplaying
    # identifying input. A replacement is final even if it landed during this POST.
    page = _reading(request, page.target.number)
    if page.target.replaced_by_number or page.context["referral_review_blocked"]:
        return _show(request, page)
    try:
        editor = _editor(request, page, identity=identity)
    except ValidationError as error:
        return _show(request, page, problem=" ".join(error.messages))
    if editor.source_id != page.source.pk:
        return _show(request, page, problem=amendments.CHANGED)
    if step == "confirm" and (
        sign_field_error(refusal) or getattr(refusal, "code", None) in {"limit", "not_rendered"}
    ):
        try:
            return _review(request, page, editor, refusal)
        except ValidationError:
            refusal = ValidationError(amendments.CHANGED)
    if step == "confirm" and request.POST.get(REMOTE_SITE_FIELD):
        # The editor does not carry the choice, so it must not turn into the laboratory unseen.
        refusal = ValidationError([*refusal.messages, SITE_AGAIN])
    return _edit(request, page, editor, step, refusal)


@handles_patient_information
@never_cache
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def amend(request, number):
    page = _reading(request, number)
    if page.target.replaced_by_number or page.context["referral_review_blocked"]:
        return _show(request, page)
    step = request.POST.get("step") if request.method == "POST" else None
    if request.method == "POST" and (
        step not in {"open", "save", "identity", "preview", "confirm", "outputs"}
        or any(len(values) != 1 for _, values in request.POST.lists())
    ):
        return _show(request, page, problem=BAD_SELECTION)
    try:
        if step == "open" or page.draft_id is None:
            if step not in {None, "open"}:
                raise PermissionDenied("Open your own amendment before editing or signing.")
            return _open(request, page)
        return _draft(request, page, step)
    except amendments.RevealRequired:
        return reveal_confirmation_views.ask(request)
    except PermissionDenied:
        page = _reading(request, number)
        if page.context["referral_review_blocked"]:
            return _show(request, page)
        raise
