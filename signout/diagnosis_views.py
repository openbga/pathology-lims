"""Staff pages that draft a case's diagnosis: add a diagnosis, change it, remove it, and the
report preview.

Only the case's pathologist drafts (signout.diagnosis checks again on the account as it holds it,
under the case lock). Each page is drawn from one reading (core.concurrency.one_reading); a form
carries the draft's revision it showed, and a save refused because the draft or the case changed
meanwhile is drawn again from a new reading, with what the person typed and the saved draft shown
beside it.

Patient information. The preview shows the patient's number, the sex and collection-year age range
the case copied and, for holders of Can view patient information, a Reveal button for the name
(patients:reveal, which notes each reveal). Drafts are read by those who work from the lists
(signout.permissions.DRAFT_READERS). Each page notes a record access.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from cases.models import Case, case_label
from cases.selectors import case_facts, part_rows
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from histology.selectors import part_grossings
from histology.status import READY_FOR_REVIEW
from patients.permissions import reading_may_see

from .diagnosis import remove_diagnosis, save_diagnosis
from .forms import DiagnosisForm
from .permissions import can_read_drafts, is_pathologist, own_roles
from .selectors import assignment_history, case_drafts, current_of, is_open

NOT_YOURS = "Only the case's pathologist drafts its diagnosis."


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


def _reading(request, pk):
    """The reader, the case's facts, its parts, its drafts and whether the reader may draft, read
    together. A case the reader may not open answers 404."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    current = current_of(assignment_history(reader, pk))
    may_draft = (
        is_open(reader, pk)
        and is_pathologist(own_roles(reader))
        and current is not None
        and current.pathologist_pk == reader.pk
    )
    return reader, facts, part_rows(reader, pk), case_drafts(reader, pk), may_draft


def _choices(parts, drafts, draft=None):
    """The parts a form offers: those no other draft covers, as (id, "A · site")."""
    others = {pk for row in drafts if draft is None or row.pk != draft.pk for pk in row.part_pks}
    return [
        (part.pk, f"{part.designator} · {part.site_text}")
        for part in parts
        if part.pk not in others
    ]


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            field = name if name in form.fields else None
            shown = form.errors.get(field or "__all__", [])
            for error in errors:
                if error not in shown:
                    form.add_error(field, error)
    else:
        for error in exc.messages:
            form.add_error(None, error)


def _draft_page(request, pk, draft_pk=None):
    with one_reading():
        reader, facts, parts, drafts, may_draft = _reading(request, pk)
        grossings = part_grossings(reader, pk)
        draft = None
        if draft_pk is not None:
            draft = next((row for row in drafts if row.pk == draft_pk), None)
            if draft is None:
                raise Http404("No such draft.")
    if not may_draft:
        if request.method == "GET":
            messages.info(request, f"{NOT_YOURS} {_note(facts)}")
            return redirect(_page_url(pk))
        raise PermissionDenied(NOT_YOURS)
    choices = _choices(parts, drafts, draft)
    saved_now = None
    if request.method == "POST":
        form = DiagnosisForm(request.POST, part_choices=choices)
        refused = None
        if form.is_valid():
            data = form.cleaned_data
            try:
                save_diagnosis(
                    actor=request.user,
                    case_id=pk,
                    parts=data["parts"],
                    text=data["text"],
                    microscopic=data["microscopic"],
                    comment=data["comment"],
                    diagnosis_id=draft.pk if draft else None,
                    expected_revision=data["revision"] if draft else None,
                )
            except ValidationError as exc:
                refused = exc
            else:
                words = "Diagnosis changed." if draft else "Diagnosis drafted."
                messages.success(request, f"{words} {_note(facts)}")
                return redirect(_page_url(pk))
        # Drawn again from a reading taken after the attempt: the typing kept, the claim set to
        # the draft as now saved, which the page shows beside the form.
        with one_reading():
            reader, facts, parts, drafts, may_draft = _reading(request, pk)
            grossings = part_grossings(reader, pk)
            if draft is not None:
                saved_now = next((row for row in drafts if row.pk == draft.pk), None)
        if not may_draft:
            raise PermissionDenied(NOT_YOURS)
        stale = "revision" in form.errors
        posted_errors = form.errors.copy()
        data = request.POST.copy()
        data["revision"] = str(saved_now.revision if saved_now else 0)
        form = DiagnosisForm(data, part_choices=_choices(parts, drafts, saved_now or draft))
        form.is_valid()
        form._errors = ErrorDict()
        for name, errors in posted_errors.items():
            if name == "revision":
                continue
            for error in errors:
                form.add_error(name if name in form.fields else None, error)
        if refused is not None:
            _errors(form, refused)
        elif stale:
            form.add_error(None, "This form is out of date: check the diagnosis and save again.")
        if draft is not None and saved_now is None:
            form.add_error(None, "This diagnosis was removed meanwhile: it is no longer changed.")
    elif draft is not None:
        form = DiagnosisForm(
            initial={
                "revision": draft.revision,
                "parts": list(draft.part_pks),
                "text": draft.text,
                "microscopic": draft.microscopic,
                "comment": draft.comment,
            },
            part_choices=choices,
        )
    else:
        form = DiagnosisForm(initial={"revision": 0}, part_choices=choices)
    grossings = part_grossings(reader, pk)
    title = (
        f"Change the diagnosis of {facts.number}" if draft else f"Add a diagnosis to {facts.number}"
    )
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(
        request,
        "signout/diagnosis_form.html",
        {
            "page_title": title,
            "crumbs": _crumbs(facts, "Change the diagnosis" if draft else "Add a diagnosis"),
            "case": facts,
            "ready": facts.status == READY_FOR_REVIEW,
            "form": form,
            "draft": draft,
            "saved_now": saved_now,
            "parts": [{"part": part, "grossing": grossings.get(part.pk)} for part in parts],
            "cancel_url": _page_url(pk),
            "submit_label": "Save the diagnosis",
            "no_choice": not form.fields["parts"].choices,
        },
    )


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
        _reader, facts, _parts, drafts, may_draft = _reading(request, pk)
    if not may_draft:
        raise PermissionDenied(NOT_YOURS)
    if not any(row.pk == draft_pk for row in drafts):
        messages.error(request, f"This diagnosis is no longer a draft of the case. {_note(facts)}")
        return redirect(_page_url(pk))
    revision = request.POST.get("revision", "")
    if not revision.isascii() or not revision.isdigit() or not 1 <= len(revision) <= 9:
        messages.error(request, f"Reopen the page and try again. {_note(facts)}")
        return redirect(_page_url(pk))
    try:
        remove_diagnosis(
            actor=request.user,
            case_id=pk,
            diagnosis_id=draft_pk,
            expected_revision=int(revision),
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
    """The report as it would read from the drafts now: not a report, never signed or sent."""
    from core.models import Lab

    with one_reading():
        reader, facts, parts, drafts, _may_draft = _reading(request, pk)
        roles = menu_reading(request, reader)
        if not can_read_drafts(roles["user_roles"]):
            raise PermissionDenied("Your role does not permit this action.")
        grossings = part_grossings(reader, pk)
        by_part = {}
        for draft in drafts:
            for part_pk in draft.part_pks:
                by_part[part_pk] = draft
        sections = []
        shown = set()
        for part in parts:
            draft = by_part.get(part.pk)
            if draft is not None and draft.pk in shown:
                continue
            if draft is not None:
                shown.add(draft.pk)
            covered = [row for row in parts if draft is not None and row.pk in draft.part_pks]
            sections.append(
                {
                    "parts": covered or [part],
                    "grossings": [grossings.get(row.pk) for row in covered or [part]],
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
