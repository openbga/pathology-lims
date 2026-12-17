"""Staff pages that code part sites and diagnoses (codes.coding): a case's Coding page, the pages
that choose a concept for a part's site or a diagnosis draft and remove a code with a reason, and
the list of diagnosis drafts of open cases with no code yet.

Every staff role reads a case's Coding page and the site codes on it; the diagnoses and their codes
are shown to those who read drafts (signout.permissions.DRAFT_READERS). The pages offer a change
only to those who may make it; codes.coding checks again on the account as it holds it. Each page
is drawn from one reading (core.concurrency.one_reading). Opening a case's Coding page is noted
(core.access, kind "record"). Patient information: none is shown.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from cases.models import Case
from cases.selectors import case_facts
from cases.status import is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from signout.permissions import can_read_drafts, can_take, may_diagnose
from signout.selectors import current_assignment

from . import coding
from .forms import CodeForm, CodeRemovalForm, DiagnosisCodeForm, UncodedFilter
from .permissions import SITE_CODER_ROLES
from .selectors import (
    case_coding,
    coded_target,
    coded_value,
    present_uncoded,
    uncoded_diagnoses,
)

CONTENTION = {"40P01", "40001"}  # deadlock_detected, serialization_failure
CHANGED_MEANWHILE = "Another change was saved meanwhile. Review the case and try again."
UNCODED_COLUMNS = {
    "number": ("case__case_type__prefix", "case__year", "case__sequence"),
    "received": "case__received_at",
    "updated": "updated_at",
}


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _contention(form, exc):
    """A deadlock or serialization failure is answered like a stale form; any other database error
    is raised."""
    if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
        raise exc
    form.add_error(None, CHANGED_MEANWHILE)


def _reading(request, pk):
    """The reader, its menu roles and the case's facts, read together; a case the reader may not
    open answers 404."""
    reader = reading_account(request)
    require_staff(reader)
    roles = menu_reading(request, reader)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    return reader, roles, facts


def _rights(reader, roles, facts):
    """What the reader may do on the case's Coding page, from the page's reading."""
    open_case = not is_closed(facts.status)
    read_drafts = can_read_drafts(roles["user_roles"])
    current = current_assignment(reader, facts.pk) if read_drafts else None
    return {
        "open_case": open_case,
        "read_drafts": read_drafts,
        "can_code_sites": open_case and bool(roles["user_roles"].intersection(SITE_CODER_ROLES)),
        "can_code_diagnoses": open_case
        and read_drafts
        and can_take(reader)
        and may_diagnose(facts, roles["user_capabilities"])
        and current is not None
        and current.pathologist_pk == reader.pk,
    }


def _page_url(pk):
    return reverse("coding:case", kwargs={"pk": pk})


def _crumbs(facts, current=None):
    crumbs = [
        ("Cases", reverse("cases:list")),
        (facts.number, reverse("cases:detail", args=[facts.pk])),
    ]
    if current is None:
        return [*crumbs, ("Coding", None)]
    return [*crumbs, ("Coding", _page_url(facts.pk)), (current, None)]


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def case_coding_page(request, pk):
    with one_reading():
        reader, roles, facts = _reading(request, pk)
        rights = _rights(reader, roles, facts)
        context = {
            "page_title": f"Coding of {facts.number}",
            "crumbs": _crumbs(facts),
            "case": facts,
            **case_coding(reader, pk, rights["read_drafts"]),
            **rights,
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "codes/case_coding.html", context)


def _closed(request, pk):
    """A form of a signed-out case: back to its Coding page, saying why."""
    messages.error(request, coding.CLOSED)
    return redirect(_page_url(pk))


def _form_page(request, pk, *, title, build, submit, target_name, reread=None):
    """Choose a concept for a part's site or a diagnosis draft: `build(reader, roles, facts,
    rights)` returns (target, form) for the reading, or raises; `submit(reader, target, data)`
    makes the change; `reread(reader, target)` reads a diagnosis draft again after a refusal
    because it moved. The page shows the case's record: each drawing is an access record."""
    posted = request.method == "POST"
    with one_reading():
        reader, roles, facts = _reading(request, pk)
        rights = _rights(reader, roles, facts)
        if not rights["open_case"]:
            return _closed(request, pk)
        target, form = build(reader, facts, rights, request.POST if posted else None)
        context = {
            "page_title": title(target),
            "crumbs": _crumbs(facts, title(target)),
            "case": facts,
            "target": target,
            "target_name": target_name,
            "form": form,
            "cancel_url": _page_url(pk),
            **roles,
        }
    if posted and form.is_valid():
        try:
            value = submit(reader, target, form.cleaned_data)
        except ValidationError as exc:
            if getattr(exc, "code", None) == "moved" and "expected_revision" in form.fields:
                # Read the draft again: the page shows it as it now stands and the next Add code
                # claims that revision (signout.diagnosis_views redraws a stale editor the same
                # way). A draft removed meanwhile leaves nothing to code.
                with one_reading():
                    fresh = reread(reader, target)
                if fresh is None:
                    messages.error(request, coding.DRAFT_REMOVED)
                    return redirect(_page_url(pk))
                data = request.POST.copy()
                data["expected_revision"] = str(fresh.revision)
                form = type(form)(data)
                form.is_valid()
                context.update(
                    target=fresh,
                    form=form,
                    page_title=title(fresh),
                    crumbs=_crumbs(facts, title(fresh)),
                )
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"{value.code} {value.display} added.")
            return redirect(_page_url(pk))
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "codes/code_form.html", context)


@transaction.non_atomic_requests
@login_required
def site_code_add(request, pk, part_pk):
    def build(reader, facts, rights, data):
        if not rights["can_code_sites"]:
            raise PermissionDenied("Your role does not permit this action.")
        part = coded_target(reader, pk, part_id=part_pk)
        if part is None:
            raise Http404("No such part.")
        return part, CodeForm(data)

    def submit(reader, part, data):
        return coding.add_site_code(
            actor=request.user, case_id=pk, part_id=part.pk, concept_id=data["concept"].pk
        )

    return _form_page(
        request,
        pk,
        title=lambda part: f"Code the site of part {part.designator}",
        build=build,
        submit=submit,
        target_name="site",
    )


@transaction.non_atomic_requests
@login_required
def diagnosis_code_add(request, pk, draft_pk):
    def build(reader, facts, rights, data):
        if not rights["can_code_diagnoses"]:
            raise PermissionDenied("Only the case's pathologist codes its diagnosis.")
        draft = coded_target(reader, pk, diagnosis_id=draft_pk)
        if draft is None:
            raise Http404("No such diagnosis.")
        return draft, DiagnosisCodeForm(data, initial={"expected_revision": draft.revision})

    def submit(reader, draft, data):
        return coding.add_diagnosis_code(
            actor=request.user,
            case_id=pk,
            diagnosis_id=draft.pk,
            expected_revision=data["expected_revision"],
            concept_id=data["concept"].pk,
        )

    return _form_page(
        request,
        pk,
        title=lambda draft: f"Code the diagnosis of {draft.parts_phrase}",
        build=build,
        submit=submit,
        target_name="diagnosis",
        reread=lambda reader, draft: coded_target(reader, pk, diagnosis_id=draft.pk),
    )


@transaction.non_atomic_requests
@login_required
def code_remove(request, pk, value_pk):
    posted = request.method == "POST"
    with one_reading():
        reader, roles, facts = _reading(request, pk)
        rights = _rights(reader, roles, facts)
        if not rights["open_case"]:
            return _closed(request, pk)
        value = coded_value(reader, pk, value_pk, rights["read_drafts"])
        if value is None:
            raise Http404("No such code.")
        allowed = rights["can_code_sites"] if value.part_pk else rights["can_code_diagnoses"]
        if not allowed:
            raise PermissionDenied("Your role does not permit this action.")
        title = f"Remove {value.code}"
        form = CodeRemovalForm(request.POST if posted else None)
        context = {
            "page_title": title,
            "crumbs": _crumbs(facts, title),
            "case": facts,
            "value": value,
            "form": form,
            "cancel_url": _page_url(pk),
            **roles,
        }
    if posted and form.is_valid():
        try:
            coding.remove_code(
                actor=request.user,
                case_id=pk,
                value_id=value.pk,
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"{value.code} removed. The removal is kept with its reason.")
            return redirect(_page_url(pk))
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))  # the page shows the record
    return render(request, "codes/code_remove.html", context)


def _refine(queryset, cleaned):
    text = (cleaned.get("q") or "").strip()
    return queryset.filter(case__number__icontains=text) if text else queryset


@transaction.non_atomic_requests
@login_required
def uncoded(request):
    """Diagnosis drafts of open cases with no code in force, for those who read drafts."""
    with one_reading():
        reader = reading_account(request)
        roles = menu_reading(request, reader)
        if not can_read_drafts(roles["user_roles"]):
            raise PermissionDenied("Your role does not permit this action.")
        return list_response(
            request,
            queryset=uncoded_diagnoses(reader),
            columns=UNCODED_COLUMNS,
            default_sort="received",
            form_class=UncodedFilter,
            refine=_refine,
            template="codes/uncoded_list.html",
            title="Uncoded diagnoses",
            placeholder="Case number",
            extra=roles,
            present=present_uncoded,
        )
