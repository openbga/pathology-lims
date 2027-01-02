"""The second review's pages: Ask for a second review (the case's pathologist), Reply (the reviewer)
and Resolve or withdraw (the case's pathologist). Who may do what and the rules are
signout.second_review, which checks again under the case lock.

Each page is drawn from one reading (core.concurrency.one_reading). Its form carries what the page
showed (`seen`): the case's draft history, and for closing, whether the request had its reply. A
change saved in between refuses the save, and the page is drawn again from a new reading with what
the person typed. Opening one of these pages is noted as a read of the case's record (core.access),
as the review page is.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from cases.models import Case
from core import access
from core.concurrency import one_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information

from .forms import AskReviewForm, CloseReviewForm, ReplyReviewForm, freeze_choices
from .permissions import can_read_drafts, is_pathologist, own_roles
from .second_review import (
    OWN_CASE,
    ask_review,
    close_review,
    draft_mark,
    reply_review,
    review_of,
    reviewers,
)
from .selectors import case_drafts, current_of, is_open, pathologist_label
from .views import _crumbs, _errors, _note, _page_url, _reading, _section

NOT_A_PATHOLOGIST = "Only an account that holds the Pathologist role takes part in a second review."
NOT_YOURS = "Only the case's pathologist asks for a second review or closes one."
NOT_THE_REVIEWER = "Only the reviewer asked replies to this second review."
NOT_OPEN = "This case is past review: second reviews are no longer asked or answered here."


def _base(request, pk):
    """The reader, the case and its current assignment, read together; the reader must read
    drafts and hold the Pathologist role. A case the reader may not open answers 404."""
    reader, facts, history = _reading(request, pk)
    if facts.gynecology_workflow:
        raise Http404("No such case.")
    if not (can_read_drafts(own_roles(reader)) and is_pathologist(own_roles(reader))):
        raise PermissionDenied(NOT_A_PATHOLOGIST)
    return reader, facts, current_of(history)


def _mine(reader, current):
    return current is not None and current.pathologist_pk == reader.pk


def _covering(drafts, part_pks):
    wanted = set(part_pks)
    return [draft for draft in drafts if wanted.intersection(draft.part_pks)]


def _redraw(form, posted, refused, seen_name="seen"):
    """Carry the posted form's errors and the service's refusal onto a form drawn again from a
    new reading (with what the person typed and that reading's `seen`)."""
    form.is_valid()
    form._errors = ErrorDict()
    for name, errors in posted.errors.items():
        if name == seen_name:
            continue
        for error in errors:
            form.add_error(name if name in form.fields else None, error)
    if refused is not None:
        _errors(form, refused)
    if seen_name in posted.errors:
        form.add_error(None, "This form is out of date: check the case and try again.")


def _render(request, facts, template, context):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, template, {"case": facts, "cancel_url": _page_url(facts.pk), **context})


# --- Ask ----------------------------------------------------------------------------------------


def _ask_reading(request, pk):
    reader, facts, current = _base(request, pk)
    if not _mine(reader, current):
        raise PermissionDenied(NOT_YOURS)
    drafts = case_drafts(reader, pk)
    choices = [
        (part_pk, f"Part {letter}")
        for draft in drafts
        for part_pk, letter in zip(draft.part_pks, draft.parts.split(", "), strict=True)
    ]
    return {
        "reader": reader,
        "facts": facts,
        "open": is_open(reader, pk),
        "drafts": drafts,
        "choices": sorted(choices, key=lambda choice: choice[1]),
        "no_reviewers": not reviewers(reader).exists(),
        "mark": draft_mark(pk),
        "section": _section(reader),
    }


def _ask_form(seen, data=None):
    form = AskReviewForm(
        data,
        part_choices=seen["choices"],
        reviewer_queryset=reviewers(seen["reader"]),
        initial={"seen": seen["mark"]},
    )
    freeze_choices(form, "reviewer")
    return form


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def ask(request, pk):
    with one_reading():
        seen = _ask_reading(request, pk)
        form = _ask_form(seen) if request.method == "GET" else None
    facts = seen["facts"]
    if not seen["open"]:
        messages.info(request, f"{NOT_OPEN} {_note(facts)}")
        return redirect(_page_url(pk))
    if request.method == "POST":
        posted = _ask_form(seen, request.POST)
        refused = None
        if posted.is_valid():
            data = posted.cleaned_data
            try:
                ask_review(
                    actor=request.user,
                    case_id=pk,
                    reviewer=data["reviewer"].pk,
                    parts=data["parts"],
                    question=data["question"],
                    seen=data["seen"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                person = pathologist_label(data["reviewer"])
                messages.success(request, f"Second review asked of {person}. {_note(facts)}")
                return redirect(_page_url(pk))
        with one_reading():
            seen = _ask_reading(request, pk)
            data = request.POST.copy()
            data["seen"] = str(seen["mark"])
            form = _ask_form(seen, data)
        _redraw(form, posted, refused)
    title = "Ask for a second review"
    return _render(
        request,
        facts,
        "signout/review_ask.html",
        {
            "page_title": title,
            "crumbs": _crumbs(facts, seen["section"], title),
            "form": form,
            "drafts": seen["drafts"],
            "no_reviewers": seen["no_reviewers"],
            "action": reverse("signout:review-ask", args=[pk]),
        },
    )


# --- Reply --------------------------------------------------------------------------------------


def _review_reading(request, pk, review_pk):
    reader, facts, current = _base(request, pk)
    review = review_of(reader, pk, review_pk)
    if review is None:
        raise Http404("No such second review.")
    drafts = _covering(case_drafts(reader, pk), review.part_pks)
    return {
        "reader": reader,
        "facts": facts,
        "current": current,
        "open": is_open(reader, pk),
        "review": review,
        "drafts": drafts,
        "mark": draft_mark(pk),
        "section": _section(reader),
    }


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def reply(request, pk, review_pk):
    with one_reading():
        seen = _review_reading(request, pk, review_pk)
    facts, review = seen["facts"], seen["review"]
    if review.reviewer_pk != seen["reader"].pk:
        raise PermissionDenied(NOT_THE_REVIEWER)
    mine = _mine(seen["reader"], seen["current"])
    if not seen["open"] or review.has_reply or not review.is_open or mine:
        # In the service's order: a case past review first, then the request, then the case's
        # pathologist (who never reviews their own case).
        if not seen["open"]:
            messages.info(request, f"{NOT_OPEN} {_note(facts)}")
        elif not review.is_open:
            messages.info(request, f"This second review is closed. {_note(facts)}")
        elif review.has_reply:
            messages.info(request, f"You replied to this second review already. {_note(facts)}")
        else:
            messages.info(request, f"{OWN_CASE} {_note(facts)}")
        return redirect(_page_url(pk))
    form = ReplyReviewForm(initial={"seen": seen["mark"]})
    if request.method == "POST":
        posted = ReplyReviewForm(request.POST)
        refused = None
        if posted.is_valid():
            try:
                reply_review(
                    actor=request.user,
                    case_id=pk,
                    review_id=review_pk,
                    agreement=posted.cleaned_data["agreement"],
                    text=posted.cleaned_data["text"],
                    seen=posted.cleaned_data["seen"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                messages.success(request, f"Reply recorded. {_note(facts)}")
                return redirect(_page_url(pk))
        with one_reading():
            seen = _review_reading(request, pk, review_pk)
        data = request.POST.copy()
        data["seen"] = str(seen["mark"])
        form = ReplyReviewForm(data)
        _redraw(form, posted, refused)
    title = "Reply to a second review"
    return _render(
        request,
        facts,
        "signout/review_reply.html",
        {
            "page_title": title,
            "crumbs": _crumbs(facts, seen["section"], title),
            "form": form,
            "review": seen["review"],
            "drafts": seen["drafts"],
            "action": reverse("signout:review-reply", args=[pk, review_pk]),
        },
    )


def _may_resolve(review, reader):
    """Resolved is offered after a reply by someone else than the reader."""
    return review.has_reply and review.replied_by_pk != reader.pk


# --- Resolve or withdraw ------------------------------------------------------------------------


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def close(request, pk, review_pk):
    with one_reading():
        seen = _review_reading(request, pk, review_pk)
    facts, review = seen["facts"], seen["review"]
    if not _mine(seen["reader"], seen["current"]):
        raise PermissionDenied(NOT_YOURS)
    if not seen["open"] or not review.is_open:
        why = NOT_OPEN if not seen["open"] else "This second review is closed already."
        messages.info(request, f"{why} {_note(facts)}")
        return redirect(_page_url(pk))
    claim = f"{review.state}.{seen['mark']}"
    form = CloseReviewForm(
        initial={"seen": claim, "outcome": request.GET.get("outcome", "")},
        replied=_may_resolve(review, seen["reader"]),
    )
    if request.method == "POST":
        posted = CloseReviewForm(request.POST, replied=True)
        refused = None
        if posted.is_valid():
            data = posted.cleaned_data
            try:
                made = close_review(
                    actor=request.user,
                    case_id=pk,
                    review_id=review_pk,
                    outcome=data["outcome"],
                    note=data["note"],
                    seen=data["seen"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                messages.success(
                    request, f"Second review {made.get_outcome_display().lower()}. {_note(facts)}"
                )
                return redirect(_page_url(pk))
        with one_reading():
            seen = _review_reading(request, pk, review_pk)
        review = seen["review"]
        data = request.POST.copy()
        data["seen"] = f"{review.state}.{seen['mark']}"
        form = CloseReviewForm(data, replied=_may_resolve(review, seen["reader"]))
        _redraw(form, posted, refused)
    title = "Resolve or withdraw a second review"
    return _render(
        request,
        facts,
        "signout/review_close.html",
        {
            "page_title": title,
            "crumbs": _crumbs(facts, seen["section"], title),
            "form": form,
            "review": review,
            "drafts": seen["drafts"],
            "action": reverse("signout:review-close", args=[pk, review_pk]),
            "own_reply": review.has_reply and not _may_resolve(review, seen["reader"]),
        },
    )
