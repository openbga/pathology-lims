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
taken after the attempt and from nothing else: everything the person typed, validated against the
parts that reading offers, the claim set to the draft as that reading has it, and every message
said from that same reading. Nothing the attempt was told is carried over, since what refused it
may have changed back by then:

- another save: the notice Saved meanwhile shows that revision beside the form, labelled;
- a save that changes nothing, said only when the form still claims the draft's revision;
- the draft's removal: the draft stays removed and the typing becomes a new draft of the parts
  that are free (the form then adds);
- a selected part another draft covers now: shown unchecked and named; one freed meanwhile and
  selected stays checked;
- the case reassigned, or past review, or the role lost: the typing is shown with nothing to save,
  to the person who was the case's pathologist; anyone else is refused;
- nothing of these in that reading (a change undone before the redraw): Nothing was saved, and
  save again.

Ordinary validation (a blank diagnosis, say) is the redrawn form's own and says nothing of other
saves.

Patient information. The preview shows the patient's number, the sex and collection-year age range
the case copied and, for holders of Can view patient information, a Reveal button for the name
(patients:reveal, which notes each reveal). Each page notes a record access.
"""

from dataclasses import dataclass, field, replace
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_http_methods

from cases.models import Case, Laterality, case_label
from cases.selectors import case_facts, part_rows
from cases.services import CANCELLED
from cases.status import CANCELLED as CANCELLED_STAGE
from consultations import reporting
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from external_systems.selectors import with_images
from further_work.presentation import review_history
from histology.selectors import case_blocks, case_slides, part_grossings
from histology.status import READY_FOR_REVIEW
from intraoperative import reporting as operative
from intraoperative.selectors import frozen_block_ids
from patients.permissions import reading_may_see
from reports.content import part_dispositions
from reports.cytology import project as cytology_projection
from reports.render import display_intraoperative
from requisitions.selectors import part_statuses
from snippets.models import Target
from snippets.selectors import editor_snippets

from . import marker_selectors
from .case_relations import relation_actions
from .diagnosis import (
    MOVED,
    NEEDS_SIGN_OUT,
    NO_CHANGE,
    NOT_ALLOWED,
    NOT_OPEN,
    REFUSED,
    REVIEW_CHANGED,
    matches_patient_context,
    needs_review,
    patient_context,
    removal_confirmations,
    remove_diagnosis,
    review_evidence,
    save_diagnosis,
)
from .forms import DiagnosisForm, RemoveConfirmForm
from .permissions import can_read_drafts, is_pathologist, may_diagnose, own_roles
from .previous_cases import case_link, note_previous_cases, previous_cases, signed_findings
from .selectors import (
    assignment_history,
    case_drafts,
    consultation_review,
    current_of,
    cytology_review,
    draft_coverage,
    draft_exists,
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
# The same when no part is free: every part is covered by another diagnosis now.
REMOVED_NONE_FREE = (
    "This diagnosis was removed meanwhile (by {person} at {time}): it stays removed and nothing "
    "was saved. Every part is covered by another diagnosis now, so it cannot be saved here: copy "
    "what you typed below if you need it, and change the diagnosis that covers the part."
)
REMOVED_NOTICE = "This diagnosis was removed: it is no longer changed."
CHANGED_BACK = (
    "Nothing was saved: the case changed while you were saving. What you typed is kept below; "
    "check it and save again."
)


def _taken_message(parts):
    """The message naming selected parts another draft covers now ("Part A is ...")."""
    letters = ", ".join(part.designator for part in parts)
    if len(parts) == 1:
        return (
            f"Part {letters} is now covered by another diagnosis of this case: it is no longer "
            "selected."
        )
    return (
        f"Parts {letters} are now covered by another diagnosis of this case: they are no longer "
        "selected."
    )


def _page_url(pk):
    return reverse("signout:case", kwargs={"pk": pk})


def _note(facts):
    return f"Case {case_label(facts.number, facts.is_demonstration)}."


def _crumbs(facts, current, back=None):
    return [
        ("Worklist", reverse("signout:worklist")),
        (facts.number, back or _page_url(facts.pk)),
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
    return f"{part.site_text}, {side.lower()}" if part.site_text else side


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
    cancelled: bool = False  # the case was cancelled (only a posted form reads it)
    parts: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    holding: bool = False
    work: list = field(default_factory=list)  # each part with its grossing, blocks and slides
    frozen_blocks: set[int] = field(default_factory=set)
    cytology: dict | None = None

    @property
    def keeps_typing(self):
        """Whether a refused form is drawn back to this reader with what they typed: the case's
        pathologist, or the one it was assigned to, who reads drafts."""
        return self.may_draft or (self.may_read and self.was_pathologist)


def _read(request, pk, draft_pk=None, *, work=True, posted=False):
    """The reader, the case, its assignment, its drafts and, with `work`, each part's gross
    description, blocks and slides, read together. A case the reader may not open answers 404,
    and so does a cancelled case, except to a posted form (`posted`) on Add or of a draft the case
    has: what was typed is given back (_cancelled)."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        cancelled = case_facts(reader, pk, records=True) if posted else None
        if (
            cancelled is None
            or cancelled.status != CANCELLED_STAGE
            or cancelled.gynecology_workflow
        ):
            raise Http404("No such case.")
        # The typing comes back only on Add or for a draft the case has (CC-30): the Change
        # address of a draft that does not exist answers as missing, cancelled or not.
        if draft_pk is not None and not draft_exists(reader, pk, draft_pk):
            raise Http404("No such draft.")
        return _cancelled(request, reader, cancelled)
    if facts.gynecology_workflow:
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
        and current.pathologist_pk == reader.pk
        and may_diagnose(facts, roles["user_capabilities"]),
        may_read=may_read,
        drafts=case_drafts(reader, pk) if may_read else draft_coverage(reader, pk),
    )
    if draft_pk is not None:
        seen.draft = next((row for row in seen.drafts if row.pk == draft_pk), None)
        if seen.draft is None and may_read:
            seen.removal = draft_removal(reader, pk, draft_pk)
    statuses = part_statuses(reader, pk)
    parts = part_rows(reader, pk)
    seen.parts = [part for part in parts if not statuses[part.pk].rejected]
    seen.rejected = [part for part in parts if statuses[part.pk].rejected]
    seen.holding = any(status.holding for status in statuses.values())
    if work:
        grossings = part_grossings(reader, pk)
        blocks = case_blocks(reader, pk)
        slides = with_images(case_slides(reader, pk))
        if seen.may_draft and blocks and facts.intraoperative_count:
            seen.frozen_blocks = frozen_block_ids(reader, pk)
        if seen.may_draft or (posted and seen.keeps_typing):
            seen.cytology = cytology_review(reader, facts, slides=slides)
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
        (
            part.pk,
            f"{part.designator} · {site}" if (site := site_of(part)) else f"Part {part.designator}",
        )
        for part in parts
        if part.pk not in others
    ]


def _claim(value):
    """The revision a posted page claims to have shown, or None when it is not one a page writes."""
    if not (isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10):
        return None
    number = int(value)
    return number if number <= 2**31 - 1 else None


def _not_drafting(seen):
    """Why the reader may not draft now, in the page's reading."""
    if seen.cancelled:
        return CANCELLED
    if not seen.pathologist:
        return NOT_ALLOWED
    if not seen.open_case:
        return NOT_OPEN
    if seen.current is None:
        return UNASSIGNED
    if seen.current.pathologist_pk == seen.reader.pk:
        return NEEDS_SIGN_OUT
    return REASSIGNED.format(person=seen.current.pathologist)


def _form_context(
    request, seen, form, *, draft, saved_now=None, adding_after_removal=False, changing=False
):
    """What the editor shows, all from reading `seen`. `changing`: a Change posted on a case
    cancelled since, whose draft the reading no longer offers."""
    facts = seen.facts
    adding = draft is None and not changing
    # A cancelled case has no review page to go back to: its own page (cases.actions).
    back = reverse("cases:detail", args=[facts.pk]) if seen.cancelled else _page_url(facts.pk)
    title = (
        f"Add a diagnosis to {facts.number}"
        if adding
        else f"Change the diagnosis of {facts.number}"
    )
    previous = previous_cases(seen.reader, facts.pk) if seen.may_draft else None
    may_edit = seen.may_draft and bool(form.fields["parts"].choices)
    choices = (
        editor_snippets(seen.reader, (Target.DIAGNOSIS, Target.MICROSCOPIC, Target.COMMENT))
        if may_edit
        else {}
    )
    return {
        "page_title": title,
        "crumbs": _crumbs(facts, "Add a diagnosis" if adding else "Change the diagnosis", back),
        "case": facts,
        "ready": facts.status == READY_FOR_REVIEW,
        "form": form,
        "draft": draft,
        "saved_now": saved_now,
        "work_parts": seen.work,
        "frozen_blocks": seen.frozen_blocks,
        "cytology_review": seen.cytology,
        "consultation_review": consultation_review(request, seen.reader, facts)
        if seen.may_draft
        else None,
        "rejected_parts": seen.rejected,
        "holding": seen.holding,
        "cancel_url": back,
        "action": reverse("signout:diagnosis-new", args=[facts.pk])
        if adding_after_removal
        else None,
        "submit_label": "Save the diagnosis",
        "no_choice": not form.fields["parts"].choices,
        "cancelled": seen.cancelled,
        "no_submit": not may_edit,
        "snippets_editable": may_edit,
        "snippet_choices": choices,
        "previous": previous,
        "relation_actions": relation_actions(seen.reader, previous) if previous else {},
        **seen.roles,
        **review_history(request, seen.reader, facts, may_order=seen.may_draft),
    }


def _form_page(request, pk, context):
    previous = context.pop("previous")
    actions = context.pop("relation_actions")
    if previous is not None:
        findings, state = signed_findings(request, request.user, previous)
        context["previous_cases"] = [
            {
                "number": case_label(item.case.number, item.case.is_demonstration),
                "url": case_link("signout:case", previous.anchor, item, args=[item.case.pk]),
                "signed": item.signed,
                "findings": findings.get(item.case.pk),
                "relation_action": actions.get(item.case.pk),
                "relation_url": case_link(
                    "signout:previous-relation", previous.anchor, item, args=[pk, item.case.pk]
                )
                if item.case.pk in actions
                else None,
            }
            for item in previous.rows
        ]
        context["previous_state"] = state
        if state == "confirm":
            context["previous_confirm"] = (
                reverse("account-confirm-reveal") + "?" + urlencode({"next": request.path})
            )
        note_previous_cases(request, previous, findings)
    access.note(
        request, AccessKind.RECORD, target=Case(pk=pk), patient_id=context["case"].patient_pk
    )
    return render(request, "signout/diagnosis_form.html", context)


def _draft_page(request, pk, draft_pk=None):
    posted = request.method == "POST"
    notice = context = None
    with one_reading():
        seen = _read(request, pk, draft_pk, work=not posted, posted=posted)
        if (
            draft_pk is not None
            and seen.draft is None
            and seen.removal is None
            and not seen.cancelled
        ):
            raise Http404("No such draft.")
        if posted:
            if not seen.keeps_typing:
                raise PermissionDenied(NOT_YOURS)
            if not _same_patient_context(request, seen, draft_pk):
                return _patient_context_changed(request, seen, draft_pk)
        elif not seen.may_draft:
            notice = NOT_YOURS if seen.open_case else NOT_OPEN
            if (
                seen.open_case
                and seen.pathologist
                and not may_diagnose(seen.facts, seen.roles["user_capabilities"])
            ):
                notice = NEEDS_SIGN_OUT
        elif draft_pk is not None and seen.draft is None:
            notice = REMOVED_NOTICE
        else:
            draft = seen.draft
            initial = {
                "revision": draft.revision if draft else 0,
                "patient_context": patient_context(seen.reader.pk, pk, draft_pk),
            }
            if needs_review(seen.facts):
                initial["review"] = review_evidence(seen.reader, pk, draft_pk)
            if draft is not None:
                initial.update(
                    parts=list(draft.part_pks),
                    text=draft.text,
                    microscopic=draft.microscopic,
                    comment=draft.comment,
                )
            form = DiagnosisForm(
                initial=initial,
                part_choices=_choices(seen.parts, seen.drafts, draft),
                reviewed=needs_review(seen.facts),
            )
            context = _form_context(request, seen, form, draft=draft)
    if context is not None:
        return _form_page(request, pk, context)
    if notice is not None:
        messages.info(request, f"{notice} {_note(seen.facts)}")
        return redirect(_page_url(pk))
    posted_form = DiagnosisForm(
        request.POST,
        part_choices=_choices(seen.parts, seen.drafts, seen.draft),
        reviewed=needs_review(seen.facts),
    )
    # The claim as the page writes it: 0 on Add, the revision shown on Change.
    claim = _claim(request.POST.get("revision"))
    fits = claim == 0 if draft_pk is None else claim is not None and claim >= 1
    if (
        seen.may_draft
        and (draft_pk is None or seen.draft is not None)
        and fits
        and (not needs_review(seen.facts) or len(request.POST.getlist("review")) == 1)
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
                expected_patient_context=data["patient_context"],
                expected_review=data.get("review"),
            )
        except ValidationError as exc:
            # The page is drawn again from a reading taken now, which says why; except a refusal
            # by the database's own rules (signout.diagnosis REFUSED), which no reading can see.
            if getattr(exc, "code", None) == "refused":
                return _redraw(request, pk, draft_pk, refused_by_database=True)
        except PermissionDenied:
            pass  # the page is drawn again from a reading taken now, which says why
        else:
            words = "Diagnosis changed." if draft_pk is not None else "Diagnosis drafted."
            messages.success(request, f"{words} {_note(seen.facts)}")
            return redirect(_page_url(pk))
    return _redraw(request, pk, draft_pk)


def _same_patient_context(request, seen, draft_pk):
    claims = request.POST.getlist("patient_context")
    return len(claims) == 1 and matches_patient_context(
        claims[0], seen.reader.pk, seen.facts.pk, draft_pk
    )


def _patient_context_changed(request, seen, draft_pk):
    # A refusal based on this identity reading must never return the typing, earlier
    # findings, or draft associated with another patient assignment.
    pk = seen.facts.pk
    can_reopen = seen.may_draft and (draft_pk is None or seen.draft is not None)
    if can_reopen:
        restart = (
            reverse("signout:diagnosis-new", args=[pk])
            if draft_pk is None
            else reverse("signout:diagnosis-edit", args=[pk, draft_pk])
        )
    else:
        restart = reverse("cases:detail", args=[pk]) if seen.cancelled else _page_url(pk)
    return render(
        request,
        "signout/diagnosis_context_changed.html",
        {
            "page_title": "Review the case before drafting",
            "restart": restart,
            "restart_label": "Reopen the diagnosis editor" if can_reopen else "Open the case",
            **seen.roles,
        },
        status=409,
    )


def _unoffered(posted, parts, choices):
    """Named parts from this reading that the form cannot offer, in letter order."""
    offered = {str(pk) for pk, _label in choices}
    named = set(posted) - offered
    return [part for part in parts if str(part.pk) in named]


def _unchanged(form, draft):
    """Whether a valid form says what draft `draft` (a DraftRow) says now: its parts and texts,
    compared as signout.diagnosis stores them."""
    data = form.cleaned_data
    return set(data["parts"]) == set(draft.part_pks) and all(
        data[name].strip() == getattr(draft, name) for name in ("text", "microscopic", "comment")
    )


def _cancelled(request, reader, facts):
    """The reading of a case cancelled after its form was drawn (cases.corrections.cancel_case):
    nothing is drafted on it any more, so it offers no part and no draft; whether the reader was
    its pathologist decides, as on any case, whether a refused form gives back what was typed."""
    roles = menu_reading(request, reader)
    history = assignment_history(reader, facts.pk, records=True)
    return Reading(
        reader=reader,
        facts=facts,
        roles=roles,
        current=None,
        open_case=False,
        pathologist=is_pathologist(own_roles(reader)),
        was_pathologist=any(row.pathologist_pk == reader.pk for row in history),
        may_draft=False,
        may_read=can_read_drafts(roles["user_roles"]),
        drafts=[],
        cancelled=True,
    )


def _redraw(request, pk, draft_pk, *, refused_by_database=False):
    """A refused form drawn again from one reading taken now, and from nothing else: the typing
    kept and validated against this reading's choices, the claim set to the draft as this reading
    has it, and every message said from this same reading. Nothing the refused attempt was told
    (the service's refusal, the posted form's errors) is carried over: what changed since may have
    changed back."""
    with one_reading():
        seen = _read(request, pk, draft_pk, posted=True)
        if not seen.keeps_typing:
            raise PermissionDenied(NOT_YOURS)
        if not _same_patient_context(request, seen, draft_pk):
            return _patient_context_changed(request, seen, draft_pk)
        draft = seen.draft  # in force, or None (a new draft, or the draft was removed)
        removed = draft_pk is not None and draft is None and not seen.cancelled
        choices = _choices(seen.parts, seen.drafts, draft)
        data = request.POST.copy()
        data["revision"] = str(draft.revision if draft else 0)
        data["patient_context"] = patient_context(seen.reader.pk, pk, None if removed else draft_pk)
        review_changed = False
        if needs_review(seen.facts):
            data.pop("review", None)
            if seen.may_draft:
                data["review"] = review_evidence(seen.reader, pk, None if removed else draft_pk)
                claims = request.POST.getlist("review")
                review_changed = len(claims) != 1 or not constant_time_compare(
                    claims[0], data["review"]
                )
        taken = _unoffered(data.getlist("parts"), seen.parts, choices)
        rejected = _unoffered(data.getlist("parts"), seen.rejected, ())
        if taken or rejected:  # shown unchecked, and named below
            gone = {str(part.pk) for part in [*taken, *rejected]}
            data.setlist("parts", [value for value in data.getlist("parts") if value not in gone])
        form = DiagnosisForm(
            data, part_choices=choices, reviewed=needs_review(seen.facts) and seen.may_draft
        )
        valid = form.is_valid()
        if seen.cancelled:
            form.errors.pop("parts", None)  # it offers no part: the message says why
        said = []
        saved_now = None
        claim = _claim(request.POST.get("revision"))
        if not seen.may_draft:
            said.append(f"{_not_drafting(seen)} {KEPT}")
        elif removed:
            # The recovery the reading allows: a new diagnosis only while some part is free.
            wording = REMOVED_MEANWHILE if choices else REMOVED_NONE_FREE
            said.append(
                wording.format(person=seen.removal.removed_by, time=_when(seen.removal.removed_at))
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
            elif valid and not taken and not rejected and seen.may_read and _unchanged(form, draft):
                said.append(NO_CHANGE)
        elif claim != 0:
            said.append(OUT_OF_DATE)
        if review_changed and not removed:
            if seen.facts.consultation_workflow:
                said.append(reporting.REVIEW_CHANGED)
            elif seen.facts.cytology_workflow:
                said.append(REVIEW_CHANGED)
            else:
                said.append(operative.REVIEW_CHANGED)
        for message in said:
            form.add_error(None, message)
        if (taken or rejected) and not data.getlist("parts"):
            form.errors.pop("parts", None)  # "required": the messages name why none is left
        if taken:
            form.add_error("parts" if choices else None, _taken_message(taken))
        if rejected:
            letters = ", ".join(part.designator for part in rejected)
            words = "was rejected" if len(rejected) == 1 else "were rejected"
            label = "Part" if len(rejected) == 1 else "Parts"
            form.add_error(
                "parts" if choices else None,
                f"{label} {letters} {words} and cannot be included in a diagnosis.",
            )
        if not form.errors:
            # Refused, though this reading finds nothing in the way: the database's own rules
            # refused it (said as the service says it), or what refused it changed back.
            form.add_error(None, REFUSED if refused_by_database else CHANGED_BACK)
        context = _form_context(
            request,
            seen,
            form,
            draft=None if removed else draft,
            saved_now=saved_now,
            adding_after_removal=removed,
            changing=seen.cancelled and draft_pk is not None,
        )
    return _form_page(request, pk, context)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def diagnosis_new(request, pk):
    return _draft_page(request, pk)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def diagnosis_edit(request, pk, draft_pk):
    return _draft_page(request, pk, draft_pk)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def diagnosis_remove(request, pk, draft_pk):
    """Remove a draft (POST, from the case page's confirmation), or, on GET, the confirmation on a
    page of its own: where the dialog cannot open (no JavaScript), the Remove link leads here."""
    with one_reading():
        seen = _read(request, pk, work=False)
        if not seen.may_draft:
            raise PermissionDenied(NOT_YOURS)
        facts = seen.facts
        shown = next((row for row in seen.drafts if row.pk == draft_pk), None)
        if shown and request.method == "GET":
            [(_, confirmation)] = removal_confirmations(seen.reader, facts, [shown])
            review = cytology_review(seen.reader, facts)
            outside = consultation_review(request, seen.reader, facts)
    if shown is None:
        messages.error(request, f"This diagnosis is no longer a draft of the case. {_note(facts)}")
        return redirect(_page_url(pk))
    if request.method == "GET":
        # A page of the case's record, as the editor is: its read is noted.
        access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
        return render(
            request,
            "signout/diagnosis_remove.html",
            {
                "page_title": f"Remove the diagnosis of {shown.parts_phrase}",
                "crumbs": _crumbs(facts, "Remove the diagnosis"),
                "case": facts,
                "draft": shown,
                "cytology_review": review,
                "consultation_review": outside,
                "form": RemoveConfirmForm(initial={"revision": confirmation}),
                "action": reverse("signout:diagnosis-remove", args=[pk, draft_pk]),
                "cancel_url": _page_url(pk),
            },
        )
    claims = request.POST.getlist("revision")
    value = claims[0] if len(claims) == 1 else ""
    expected_review = None
    if needs_review(facts):
        value, _, expected_review = value.partition(".")
    revision = _claim(value)
    if revision is None or not 1 <= revision <= 10**9 - 1:
        messages.error(request, f"Reopen the page and try again. {_note(facts)}")
        return redirect(_page_url(pk))
    try:
        remove_diagnosis(
            actor=request.user,
            case_id=pk,
            diagnosis_id=draft_pk,
            expected_revision=revision,
            expected_review=expected_review,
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
        if facts is None or facts.gynecology_workflow:
            raise Http404("No such case.")
        roles = menu_reading(request, reader)
        if not can_read_drafts(roles["user_roles"]):
            raise PermissionDenied("Your role does not permit this action.")
        statuses = part_statuses(reader, pk)
        all_parts = part_rows(reader, pk)
        parts = [part for part in all_parts if not statuses[part.pk].rejected]
        wording = part_dispositions(facts.pk)
        grossings = part_grossings(reader, pk)
        dispositions = [
            {
                "part": part,
                "wording": wording[part.designator],
                "grossing": grossings.get(part.pk) if statuses[part.pk].rejected else None,
            }
            for part in all_parts
            if part.designator in wording
        ]
        drafts = case_drafts(reader, pk)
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
            "consultation": reporting.project(pk) if facts.consultation_workflow else None,
            "intraoperative": display_intraoperative(operative.project(pk))
            if facts.intraoperative_count
            else (),
            "has_intraoperative_history": bool(facts.intraoperative_count),
            "cytology": cytology_projection(pk) if facts.cytology_workflow else None,
            "marker_rows": tuple(
                replace(row, history=(row.current,), may_edit=False)
                for row in marker_selectors.review_outputs(facts, roles=roles["user_roles"])
                if row.current is not None
            ),
            "dispositions": dispositions,
            "holding": any(status.holding for status in statuses.values()),
            "missing": [part for part in parts if part.pk not in by_part],
            "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "signout/preview.html", context)
