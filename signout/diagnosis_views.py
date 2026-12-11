"""Staff pages that draft a case's diagnosis: add a diagnosis, change it, remove it, and the
report preview.

Only the case's pathologist drafts (signout.diagnosis checks again on the account as it holds it,
under the case lock). Each page is drawn from one reading (core.concurrency.one_reading): the
account and its roles, the case, its assignment, its parts with their gross descriptions, blocks
and slides, and its drafts, so the stage the page shows and the specimen facts beside the form
describe the same moment. Draft wording is read only for signout.permissions.DRAFT_READERS: for
anyone else a page reads which parts the drafts cover (signout.selectors.draft_coverage), and the
preview is refused before any draft is read.

A form carries the draft's revision it showed. A refused save is drawn again from one reading
taken after the attempt, with everything the person typed, the claim set to the draft as that
reading has it, and what changed meanwhile said from that same reading:

- another save: the notice Saved meanwhile shows that revision beside the form, labelled;
- the draft's removal: the draft stays removed and the typing becomes a new draft of the parts
  that are free (the form then adds);
- the case reassigned, or past review, or the role lost: the typing is shown with nothing to save,
  to the person who was the case's pathologist; anyone else is refused.

Ordinary validation (a blank diagnosis, say) says nothing of other saves.

Patient information. The preview shows the patient's number, the sex and collection-year age range
the case copied and, for holders of Can view patient information, a Reveal button for the name
(patients:reveal, which notes each reveal). Each page notes a record access.
"""

from dataclasses import dataclass, field

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from cases.models import Case, Laterality, case_label
from cases.selectors import case_facts, part_rows
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from histology.selectors import case_blocks, case_slides, part_grossings
from histology.status import READY_FOR_REVIEW
from patients.permissions import reading_may_see

from .diagnosis import MOVED, NOT_ALLOWED, NOT_OPEN, remove_diagnosis, save_diagnosis
from .forms import DiagnosisForm
from .permissions import can_read_drafts, is_pathologist, own_roles
from .selectors import (
    assignment_history,
    case_drafts,
    current_of,
    draft_coverage,
    draft_removal,
    is_open,
)

NOT_YOURS = "Only the case's pathologist drafts its diagnosis."
KEPT = "Nothing was saved; what you typed is kept below."
REASSIGNED = (
    "This case is assigned to {person} now: only the case's pathologist drafts its diagnosis."
)
UNASSIGNED = "This case has no pathologist now: only the case's pathologist drafts its diagnosis."
OUT_OF_DATE = "This form is out of date: check the diagnosis and save again."
REMOVED_MEANWHILE = (
    "This diagnosis was removed meanwhile (by {person} at {time}): it stays removed and nothing "
    "was saved. What you typed is kept: save it as a new diagnosis of the parts that are free."
)
REMOVED_NOTICE = "This diagnosis was removed: it is no longer changed."
# The refusals a redrawn page says again from its own reading (signout.diagnosis's codes).
STATE_CODES = {"moved", "removed", "not_open", "not_assigned", "not_yours", "not_allowed"}


def _page_url(pk):
    return reverse("signout:case", kwargs={"pk": pk})


def _note(facts):
    return f"Case {case_label(facts.number, facts.is_demonstration)}."


def _crumbs(facts, current):
    return [
        ("Worklist", reverse("signout:worklist")),
        (facts.number, _page_url(facts.pk)),
        (current, None),
    ]


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


def site_of(part):
    """A part's source as the drafting pages name it: its site, with its side where the
    requisition gives one ("Forearm, left")."""
    side = part.laterality
    if not side or side == Laterality.NOT_APPLICABLE.label:
        return part.site_text
    return f"{part.site_text}, {side.lower()}"


@dataclass
class Reading:
    """What one reading of a drafting page holds."""

    reader: object
    facts: object
    roles: dict
    current: object  # signout.selectors.AssignmentFacts, or None
    open_case: bool
    pathologist: bool  # holds the Pathologist role itself
    was_pathologist: bool  # named by an assignment of this case
    may_draft: bool
    may_read: bool
    drafts: list  # DraftRow for a draft reader, DraftCover otherwise
    draft: object = None  # the draft asked for, in force
    removal: object = None  # its removal, when it was removed
    parts: list = field(default_factory=list)
    work: list = field(default_factory=list)  # each part with its grossing, blocks and slides

    @property
    def keeps_typing(self):
        """Whether a refused form is drawn back to this reader with what they typed: the case's
        pathologist, or the one it was assigned to, who reads drafts."""
        return self.may_draft or (self.may_read and self.was_pathologist)


def _read(request, pk, draft_pk=None, *, work=True):
    """The reader, the case, its assignment, its drafts and, with `work`, each part's gross
    description, blocks and slides, read together. A case the reader may not open answers 404."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    roles = menu_reading(request, reader)
    history = assignment_history(reader, pk)
    current = current_of(history)
    open_case = is_open(reader, pk)
    pathologist = is_pathologist(own_roles(reader))
    may_read = can_read_drafts(roles["user_roles"])
    seen = Reading(
        reader=reader,
        facts=facts,
        roles=roles,
        current=current,
        open_case=open_case,
        pathologist=pathologist,
        was_pathologist=any(row.pathologist_pk == reader.pk for row in history),
        may_draft=open_case
        and pathologist
        and current is not None
        and current.pathologist_pk == reader.pk,
        may_read=may_read,
        drafts=case_drafts(reader, pk) if may_read else draft_coverage(reader, pk),
    )
    if draft_pk is not None:
        seen.draft = next((row for row in seen.drafts if row.pk == draft_pk), None)
        if seen.draft is None and may_read:
            seen.removal = draft_removal(reader, pk, draft_pk)
    seen.parts = part_rows(reader, pk)
    if work:
        grossings = part_grossings(reader, pk)
        blocks = case_blocks(reader, pk)
        slides = case_slides(reader, pk)
        seen.work = [
            {
                "part": part,
                "grossing": grossings.get(part.pk),
                "blocks": [block for block in blocks if block.part_pk == part.pk],
                "slides": [slide for slide in slides if slide.part_pk == part.pk],
            }
            for part in seen.parts
        ]
    return seen


def _choices(parts, drafts, draft=None):
    """The parts a form offers: those no other draft covers, as (id, "A · site, side")."""
    others = {pk for row in drafts if draft is None or row.pk != draft.pk for pk in row.part_pks}
    return [
        (part.pk, f"{part.designator} · {site_of(part)}") for part in parts if part.pk not in others
    ]


def _claim(value):
    """The revision a posted page claims to have shown, or None when it is not one a page writes."""
    if not (isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10):
        return None
    number = int(value)
    return number if number <= 2**31 - 1 else None


def _errors(form, exc, *, skip=()):
    """The refusal's messages on the form, each once: an entry's under its field, the rest at the
    top; those whose code is in `skip` are left out (the page says them from its own reading)."""
    if isinstance(exc, PermissionDenied):  # the role, lost by the time the service held it
        if "not_allowed" not in skip:
            form.add_error(None, str(exc) or NOT_ALLOWED)
        return
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            field_name = name if name in form.fields else None
            shown = form.errors.get(field_name or "__all__", [])
            for error in errors:
                for message in error.messages:
                    if error.code not in skip and message not in shown:
                        form.add_error(field_name, message)
    else:
        for error in exc.error_list:
            if error.code not in skip:
                for message in error.messages:
                    form.add_error(None, message)


def _not_drafting(seen):
    """Why the reader may not draft now, in the page's reading."""
    if not seen.pathologist:
        return NOT_ALLOWED
    if not seen.open_case:
        return NOT_OPEN
    if seen.current is None:
        return UNASSIGNED
    return REASSIGNED.format(person=seen.current.pathologist)


def _form_context(seen, form, *, draft, saved_now=None, adding_after_removal=False):
    """What the editor shows, all from reading `seen`."""
    facts = seen.facts
    adding = draft is None
    title = (
        f"Add a diagnosis to {facts.number}"
        if adding
        else f"Change the diagnosis of {facts.number}"
    )
    return {
        "page_title": title,
        "crumbs": _crumbs(facts, "Add a diagnosis" if adding else "Change the diagnosis"),
        "case": facts,
        "ready": facts.status == READY_FOR_REVIEW,
        "form": form,
        "draft": draft,
        "saved_now": saved_now,
        "work_parts": seen.work,
        "cancel_url": _page_url(facts.pk),
        "action": reverse("signout:diagnosis-new", args=[facts.pk])
        if adding_after_removal
        else None,
        "submit_label": "Save the diagnosis",
        "no_choice": not form.fields["parts"].choices,
        "no_submit": not seen.may_draft or not form.fields["parts"].choices,
        **seen.roles,
    }


def _form_page(request, pk, context):
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "signout/diagnosis_form.html", context)


def _draft_page(request, pk, draft_pk=None):
    posted = request.method == "POST"
    notice = context = None
    with one_reading():
        seen = _read(request, pk, draft_pk, work=not posted)
        if draft_pk is not None and seen.draft is None and seen.removal is None:
            raise Http404("No such draft.")
        if posted:
            pass
        elif not seen.may_draft:
            notice = NOT_YOURS if seen.open_case else NOT_OPEN
        elif draft_pk is not None and seen.draft is None:
            notice = REMOVED_NOTICE
        else:
            draft = seen.draft
            initial = {"revision": draft.revision if draft else 0}
            if draft is not None:
                initial.update(
                    parts=list(draft.part_pks),
                    text=draft.text,
                    microscopic=draft.microscopic,
                    comment=draft.comment,
                )
            form = DiagnosisForm(
                initial=initial, part_choices=_choices(seen.parts, seen.drafts, draft)
            )
            context = _form_context(seen, form, draft=draft)
    if context is not None:
        return _form_page(request, pk, context)
    if notice is not None:
        messages.info(request, f"{notice} {_note(seen.facts)}")
        return redirect(_page_url(pk))
    if not seen.keeps_typing:
        raise PermissionDenied(NOT_YOURS)
    posted_form = DiagnosisForm(
        request.POST, part_choices=_choices(seen.parts, seen.drafts, seen.draft)
    )
    # The claim as the page writes it: 0 on Add, the revision shown on Change.
    claim = _claim(request.POST.get("revision"))
    fits = claim == 0 if draft_pk is None else claim is not None and claim >= 1
    refused = None
    if (
        seen.may_draft
        and (draft_pk is None or seen.draft is not None)
        and fits
        and posted_form.is_valid()
    ):
        data = posted_form.cleaned_data
        try:
            save_diagnosis(
                actor=request.user,
                case_id=pk,
                parts=data["parts"],
                text=data["text"],
                microscopic=data["microscopic"],
                comment=data["comment"],
                diagnosis_id=draft_pk,
                expected_revision=claim if draft_pk is not None else None,
            )
        except (ValidationError, PermissionDenied) as exc:
            refused = exc
        else:
            words = "Diagnosis changed." if draft_pk is not None else "Diagnosis drafted."
            messages.success(request, f"{words} {_note(seen.facts)}")
            return redirect(_page_url(pk))
    else:
        posted_form.is_valid()
    return _redraw(request, pk, draft_pk, posted_form, refused)


def _redraw(request, pk, draft_pk, posted_form, refused):
    """A refused form drawn again from one reading taken now: the typing kept, the claim set to the
    draft as this reading has it, and what changed meanwhile said from this same reading."""
    with one_reading():
        seen = _read(request, pk, draft_pk)
        if not seen.keeps_typing:
            raise PermissionDenied(NOT_YOURS)
        draft = seen.draft  # in force, or None (a new draft, or the draft was removed)
        removed = draft_pk is not None and draft is None
        data = request.POST.copy()
        data["revision"] = str(draft.revision if draft else 0)
        form = DiagnosisForm(data, part_choices=_choices(seen.parts, seen.drafts, draft))
        form.is_valid()
        form._errors = ErrorDict()
        for name, errors in posted_form.errors.items():
            if name == "revision":
                continue
            for error in errors:
                form.add_error(name if name in form.fields else None, error)
        said = []
        saved_now = None
        claim = _claim(request.POST.get("revision"))
        if not seen.may_draft:
            said.append(f"{_not_drafting(seen)} {KEPT}")
        elif removed:
            said.append(
                REMOVED_MEANWHILE.format(
                    person=seen.removal.removed_by, time=_when(seen.removal.removed_at)
                )
            )
        elif draft is not None:
            if claim is None or not 1 <= claim <= draft.revision:
                said.append(OUT_OF_DATE)
            elif claim < draft.revision:
                saved_now = draft
                said.append(
                    MOVED.format(
                        now=draft.revision, person=draft.updated_by, time=_when(draft.updated_at)
                    )
                )
        elif claim != 0:
            said.append(OUT_OF_DATE)
        if refused is not None:
            _errors(form, refused, skip=STATE_CODES if said else ())
        for message in said:
            form.add_error(None, message)
        context = _form_context(
            seen,
            form,
            draft=None if removed else draft,
            saved_now=saved_now,
            adding_after_removal=removed,
        )
    return _form_page(request, pk, context)


@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def diagnosis_new(request, pk):
    return _draft_page(request, pk)


@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def diagnosis_edit(request, pk, draft_pk):
    return _draft_page(request, pk, draft_pk)


@require_POST
@transaction.non_atomic_requests
@login_required
def diagnosis_remove(request, pk, draft_pk):
    with one_reading():
        seen = _read(request, pk, work=False)
    if not seen.may_draft:
        raise PermissionDenied(NOT_YOURS)
    facts = seen.facts
    if not any(row.pk == draft_pk for row in seen.drafts):
        messages.error(request, f"This diagnosis is no longer a draft of the case. {_note(facts)}")
        return redirect(_page_url(pk))
    revision = _claim(request.POST.get("revision", ""))
    if revision is None or not 1 <= revision <= 10**9 - 1:
        messages.error(request, f"Reopen the page and try again. {_note(facts)}")
        return redirect(_page_url(pk))
    try:
        remove_diagnosis(
            actor=request.user, case_id=pk, diagnosis_id=draft_pk, expected_revision=revision
        )
    except ValidationError as exc:
        for error in exc.messages:
            messages.error(request, f"{error} {_note(facts)}")
    else:
        messages.success(request, f"Diagnosis removed. {_note(facts)}")
    return redirect(_page_url(pk))


@transaction.non_atomic_requests
@login_required
def preview(request, pk):
    """The report as it would read from the drafts now: not a report, never signed or sent. Each
    part keeps its own source and gross description, also where one diagnosis covers several."""
    from core.models import Lab

    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk)
        if facts is None:
            raise Http404("No such case.")
        roles = menu_reading(request, reader)
        if not can_read_drafts(roles["user_roles"]):
            raise PermissionDenied("Your role does not permit this action.")
        parts = part_rows(reader, pk)
        drafts = case_drafts(reader, pk)
        grossings = part_grossings(reader, pk)
        by_part = {part_pk: draft for draft in drafts for part_pk in draft.part_pks}
        sections = []
        shown = set()
        for part in parts:
            draft = by_part.get(part.pk)
            if draft is not None and draft.pk in shown:
                continue
            if draft is not None:
                shown.add(draft.pk)
            covered = [row for row in parts if draft is not None and row.pk in draft.part_pks]
            grouped = len(covered) > 1
            sections.append(
                {
                    "parts": [
                        {
                            "part": row,
                            "site": site_of(row),
                            "grossing": grossings.get(row.pk),
                            "gross_label": f"Gross description, part {row.designator}"
                            if grouped
                            else "Gross description",
                        }
                        for row in covered or [part]
                    ],
                    "draft": draft,
                }
            )
        context = {
            "page_title": f"Report preview of {facts.number}",
            "crumbs": _crumbs(facts, "Report preview"),
            "case": facts,
            "ready": facts.status == READY_FOR_REVIEW,
            "report_lab": Lab.objects.filter(pk=1).first(),
            "sections": sections,
            "missing": [part for part in parts if part.pk not in by_part],
            "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "signout/preview.html", context)
