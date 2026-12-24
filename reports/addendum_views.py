"""Enter, review and sign an addendum to the report version selected by the pathologist."""

import re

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
from custody.material import valid_id
from further_work import links, selectors
from further_work.models import Event, EventKind
from referrals import dispatch_selectors
from referrals.models import Source
from signout import marker_selectors

from . import referrals
from .forms import (
    REMOTE_SITE_FIELD,
    SIGN_FIELDS,
    AddendumDraftForm,
    AddendumReviewForm,
    errors_of,
    sign_field_error,
)
from .models import ReportVersion
from .render import display_markers
from .selectors import version_facts, version_orders
from .services import ADDENDUM_CHANGED, can_add_addendum, preview_addendum, sign_addendum
from .stage import SIGNED_OUT
from .views import _call_log_url, _case_url, _section

ENTRY_FIELDS = {
    "csrfmiddlewaretoken",
    "step",
    "text",
    "results",
    "referral_source",
    REMOTE_SITE_FIELD,
}
REVIEW_FIELDS = ENTRY_FIELDS | {"edit", "seen", PASSWORD_FIELD, CODE_FIELD}


def _selected_id(request, name):
    keys = request.GET.getlist(name)
    if not keys:
        return None
    if len(keys) != 1 or not re.fullmatch(r"[1-9][0-9]{0,18}", keys[0]):
        raise Http404
    key = int(keys[0])
    if not valid_id(key):
        raise Http404
    return key


def _selected_work(request, reader, target, key):
    if key is None:
        return None, False
    selected = links.for_addendum(reader, target.case_pk, key)
    if selected is None:
        # Distinguish a withdrawn or reported completion on this readable case
        # from an unrelated or made-up reference. Never offer an unlinked form.
        if not Event.objects.filter(
            pk=key,
            order__case_id=target.case_pk,
            order__target__isnull=False,
            kind=EventKind.COMPLETED,
        ).exists():
            raise Http404
    elif target.pk != selected.current_target_id:
        if not target.replaced_by_number:
            raise Http404
        requested, _ = version_orders(reader, target)
        if selected.order_id not in {order.pk for order in requested}:
            raise Http404
    selectors.note(request, reader, target.case_pk)
    return selected, selected is None


def _selected_referral(request, reader, target, source_id):
    if source_id is None:
        return None, None
    selected = referrals.for_addendum(reader, target.case_pk, source_id)
    if selected is None:
        dispatch_id = (
            Source.objects.filter(pk=source_id, dispatch__case_id=target.case_pk)
            .values_list("dispatch_id", flat=True)
            .first()
        )
        if dispatch_id is None:
            raise Http404
    else:
        dispatch_id = selected.dispatch_id
        if target.pk != selected.current_target_id:
            if not target.replaced_by_number:
                raise Http404
            # An older link can explain its own replacement. An unrelated signed
            # target, even if replaced, has no addendum action for this original.
            replaces = dict(
                ReportVersion.objects.filter(
                    report__case_id=target.case_pk, sequence__gt=target.sequence
                ).values_list("replaces_id", "pk")
            )
            current_id = target.pk
            while current_id in replaces:
                current_id = replaces[current_id]
            if current_id != selected.current_target_id:
                raise Http404
    dispatch_selectors.note(request, reader, target.case_pk)
    history = reverse("referrals:source-history", args=[target.case_pk, dispatch_id])
    return selected, f"{history}#original-{source_id}"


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
    completion_id = _selected_id(request, "completion")
    referral_id = _selected_id(request, "referral")
    if completion_id is not None and referral_id is not None:
        raise Http404
    completion, unavailable = _selected_work(request, reader, target, completion_id)
    referral, history_url = _selected_referral(request, reader, target, referral_id)
    if referral_id and (not referral or referral.current_target_id != target.pk):
        unavailable = True
    linked_url = None
    marker = None
    if completion is not None:
        linked_url = reverse(
            "reports:add_addendum",
            args=[completion.current_target_number],
            query={"completion": completion.pk},
        )
        if completion.current_target_id == target.pk:
            editor = marker_selectors.editor(reader, target.case_pk, completion_id=completion.pk)
            if editor:
                marker = editor.row
    elif referral is not None:
        linked_url = reverse(
            "reports:add_addendum", args=[target.number], query={"referral": referral.pk}
        )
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
        "completion": completion,
        "referral": referral,
        "referral_id": referral_id,
        "referral_history_url": history_url,
        "marker": marker,
        "unavailable": unavailable,
        "linked_url": linked_url,
        "cancel_url": cancel,
        "call_log_url": _call_log_url(reader, target.case_pk),
        **menu_reading(request, reader),
    }
    return reader, context, patient_id


def _review_form(preview, refusal=None, remote_site=""):
    """Carry only the reviewed narrative and evidence, and the remote site chosen before. Draw the
    factors empty on every answer."""
    return AddendumReviewForm.review(
        preview,
        refusal=refusal,
        text=preview.text,
        results=preview.entered_results,
        referral_source=preview.referral.pk if preview.referral else "",
        remote_site=remote_site,
    )


def _draft_form(text, results, remote_site, context, refusal=None):
    referral = context["referral"]
    data = {"step": "preview", "text": text, REMOTE_SITE_FIELD: remote_site}
    if referral:
        data["referral_source"] = str(referral.pk)
    else:
        data["results"] = results
    form = AddendumDraftForm(data, completion=context["completion"], referral=referral)
    if refusal is not None:
        for field, errors in errors_of(refusal):
            if field in SIGN_FIELDS:
                field = None
            for error in errors:
                if error not in form.errors.get(field or "__all__", ()):
                    form.add_error(field if field in form.fields else None, error)
    return form


def _preview(reader, target, text, results, selection):
    return preview_addendum(
        reader, target.case_pk, target.pk, text=text, results=results, **selection
    )


def _retry_review(refusal, reader, target, text, results, seen, selection):
    """Keep a refused confirmation only if all its evidence still agrees with this reading."""
    if not sign_field_error(refusal) and getattr(refusal, "code", None) not in {
        "limit",
        "not_rendered",
    }:
        return None
    try:
        checked = _preview(reader, target, text, results, selection)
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
    preview = None
    reader, context, patient_id = _reading(request, number)
    target = context["target"]
    completion = context["completion"]
    referral = context["referral"]
    referral_id = context["referral_id"]
    selection = {
        "completion_id": completion.pk if completion else None,
        "referral_source_id": referral_id,
    }
    post = request.POST
    if posted and post.getlist("referral_source") != ([str(referral_id)] if referral_id else []):
        raise Http404
    step = post.get("step", "") if posted else ""
    fields = REVIEW_FIELDS if step == "confirm" else ENTRY_FIELDS
    valid_post = (
        step in {"preview", "confirm"}
        and not (post.keys() - fields)
        and not request.FILES
        and all(len(values) == 1 for _, values in post.lists())
        and ("edit" not in post or post["edit"] == "1")
        and not (referral_id and post.get("results", "").strip())
    )
    text = post.get("text", "") if posted and len(post.getlist("text")) == 1 else ""
    results = post.get("results", "") if posted and len(post.getlist("results")) == 1 else ""
    remote_site = post.get(REMOTE_SITE_FIELD, "") if posted else ""
    form = (
        _draft_form(text, results, remote_site, context)
        if posted
        else AddendumDraftForm(completion=completion, referral=referral)
    )
    if context["unavailable"] or target.replaced_by_number:
        form = None
    elif posted and not valid_post:
        form = _draft_form(text, results, remote_site, context, ValidationError(ADDENDUM_CHANGED))
    elif step == "preview" and form.is_valid():
        try:
            preview = _preview(
                reader,
                target,
                form.cleaned_data["text"],
                form.cleaned_data.get("results", ""),
                selection,
            )
        except ValidationError as refusal:
            reader, context, patient_id = _reading(request, number)
            form = _draft_form(text, results, remote_site, context, refusal)
        else:
            form = _review_form(preview, remote_site=remote_site)
    elif step == "confirm" and post.get("edit") != "1":
        seen = post.get("seen", "")
        try:
            made = sign_addendum(
                actor=request.user,
                case_id=target.case_pk,
                target_id=target.pk,
                text=text,
                results=results,
                password=post.get(PASSWORD_FIELD, ""),
                otp=post.get(CODE_FIELD) or None,
                seen=seen,
                remote_site=post.get(REMOTE_SITE_FIELD),
                **selection,
            )
        except ValidationError as refusal:
            reader, context, patient_id = _reading(request, number)
            preview = _retry_review(
                refusal, reader, context["target"], text, results, seen, selection
            )
            if preview is not None:
                form = _review_form(preview, refusal, remote_site)
            else:
                if sign_field_error(refusal):
                    refusal = ValidationError(ADDENDUM_CHANGED)
                form = _draft_form(text, results, remote_site, context, refusal)
        else:
            _note_reading(request, context, patient_id)
            messages.success(request, f"Addendum {made.number} is issued.")
            return redirect("reports:version", number=made.number)

    if preview is not None and (
        preview.source_id != context["source"].pk or preview.referral != context["referral"]
    ):
        # Refresh the draft if the shared report or the exact send-out review changed.
        reader, context, patient_id = _reading(request, number)
        form = _draft_form(text, results, remote_site, context, ValidationError(ADDENDUM_CHANGED))
        preview = None
    if context["unavailable"] or context["target"].replaced_by_number:
        form = preview = None
    _note_reading(request, context, patient_id)
    # The signing step must show only the results bound to its review.
    if preview is not None:
        context["markers"] = display_markers(preview.markers)
        context["marker"] = None
    context.update(form=form, preview=preview)
    return render(request, "reports/addendum.html", context)
