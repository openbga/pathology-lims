"""Staff pages of the sign-out work: the Worklist, Unassigned cases, a case's review page, and the
pages that assign, reassign and take a case. The review page offers Sign out (reports:sign) to the
case's pathologist when the sign-out's rules allow it, says why not to a pathologist otherwise, and
lists the case's report versions; a signed-out case offers no draft, assign or take action.

Who may do what is signout.permissions; signout.services checks again on the account as it holds
it. Each page is drawn from one reading (core.concurrency.one_reading): the account, its roles,
the case and its assignments agree. A form carries the assignment it showed (`seen`); a change
saved meanwhile refuses the save, and the page is drawn again from a new reading, with what the
person typed and the case's assignment as it now stands.

Patient information. The lists and the review page show the case number, the patient's number,
the sex and the collection-year age range the case copied. Holders of Can view patient
information reveal the patient's name one row at a time (patients:reveal, which checks the
capability and the laboratory's confirmation rule and notes each reveal). Opening a case's review
page is noted (core.access, kind "record").
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_http_methods, require_POST

from accounts.roles import has_role
from cases.models import Case, case_label
from cases.selectors import case_facts, part_rows
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from cytology.permissions import REVIEW_ROLES
from external_systems.selectors import with_images
from further_work.presentation import review_history
from histology.selectors import case_blocks, case_slides, part_grossings
from histology.status import READY_FOR_REVIEW
from intraoperative.selectors import frozen_block_ids
from intraoperative.selectors import summary_in_reading as intraoperative_summary
from patients.permissions import reading_may_see
from reports.amendments import can_amend
from reports.call_selectors import can_log
from reports.selectors import case_versions, signing_blockers
from reports.services import can_add_addendum
from requisitions.selectors import part_statuses

from . import marker_selectors
from .case_relations import recorded_link_index
from .diagnosis import removal_confirmations
from .forms import (
    AssignForm,
    OwnWorklistFilter,
    TakeForm,
    UnassignedFilter,
    WorklistFilter,
    freeze_choices,
)
from .permissions import (
    ASSIGN_ROLES,
    GYNECOLOGY_UNAVAILABLE,
    LIST_ROLES,
    can_read_drafts,
    is_pathologist,
    may_diagnose,
    own_roles,
)
from .permissions import (
    can_take as can_order,
)
from .previous_cases import check_previous_open
from .relation_views import recorded_link_panel
from .second_review import asked_of, case_reviews, closing_rows
from .selectors import (
    GROUPS,
    HISTOLOGY,
    READY,
    assignment_history,
    case_drafts,
    consultation_review,
    current_of,
    cytology_review,
    draft_coverage,
    draft_history,
    is_open,
    narrow_to_group,
    pathologist_label,
    present_rows,
    unassigned_rows,
    worklist_rows,
)
from .services import assign_case, take_case

LIST_COLUMNS = {
    "number": ("case_type__prefix", "year", "sequence"),
    # The queue's order: ready for review first, then by priority, then the oldest receipt.
    "priority": "queue_rank",
    "received": "received_at",
    "type": "case_type__name",
    "client": "client__name",
    "parts": "part_count",
    "status": "status",
}


def _refine(queryset, cleaned):
    """Filters that are not a plain match: the stage group (the selectors' own narrowing,
    signout.selectors.narrow_to_group) and the case number."""
    group = cleaned.get("group") or None
    if group:
        queryset = narrow_to_group(queryset, group)
    text = (cleaned.get("q") or "").strip()
    if text:
        queryset = queryset.filter(number__icontains=text)
    if cleaned.get("ahead") == "yes":
        from catalog.selectors import ahead_of_default

        queryset = queryset.filter(ahead_of_default("priority"))
    if cleaned.get("due"):
        from cases.turnaround import narrow

        queryset = narrow(queryset, cleaned["due"])
    return queryset


# How both lists filter their rows, for list_response and for a figure that counts a list through
# core.lists.filtered_rows(base, params, form_class=..., **LIST_FILTERS), base being
# worklist_rows(user, pathologist_id) or unassigned_rows(user) (or their *_cases selectors) and
# params the list's query string (group, q, case_type, priority, ahead, due).
LIST_FILTERS = {
    "search_fields": (),  # in _refine: the case number
    "filter_fields": {"case_type": "case_type", "priority": "priority"},
    "refine": _refine,
}


def _list_context(request, reader):
    roles = menu_reading(request, reader)
    return roles, {
        **roles,
        "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
        "can_assign": bool(roles["user_roles"].intersection(ASSIGN_ROLES)),
        "can_take": is_pathologist(own_roles(reader)),
        "groups": GROUPS,
        "ready_group": READY,
        "histology_group": HISTOLOGY,
    }


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def worklist(request):
    """A pathologist's cases: those ready for review first, then those still in histology, each by
    priority and receipt. A pathologist reads their own; those who assign choose whose."""
    with one_reading():
        reader = reading_account(request)
        roles, context = _list_context(request, reader)
        if not roles["user_roles"].intersection(LIST_ROLES):
            raise PermissionDenied("Your role does not permit this action.")
        assigner = context["can_assign"]
        form_class = WorklistFilter if assigner else OwnWorklistFilter
        form = form_class(request.GET)
        # The pathologist chosen, when that choice is valid, even if another filter is not: the
        # list is then shown as refused, and clearing the filters keeps whose list it is.
        form.is_valid()
        chosen = (
            form.cleaned_data.get("pathologist")
            if assigner and "pathologist" not in form.errors
            else None
        )
        if chosen is not None:
            whose = chosen
        elif context["can_take"]:
            whose = reader
        else:
            whose = None
        rows = worklist_rows(reader, whose.pk if whose else 0)
        own = whose is not None and whose.pk == reader.pk
        # The choice of pathologist says whose list this is; the other filters narrow it. An empty
        # list of a chosen pathologist is their empty worklist, and clearing the filters keeps the
        # choice.
        narrowed = form.is_valid() and any(
            value not in (None, "", [], ())
            for name, value in form.cleaned_data.items()
            if name != "pathologist"
        )
        whose_url = request.path
        if chosen is not None:
            whose_url += "?" + urlencode({"pathologist": chosen.pk})
        return list_response(
            request,
            queryset=rows,
            columns=LIST_COLUMNS,
            default_sort="priority",
            form_class=form_class,
            **LIST_FILTERS,
            template="signout/worklist.html",
            title="Worklist",
            placeholder="Case number",
            inline=("pathologist", "group") if assigner else ("group",),
            more=("case_type", "priority", "ahead", "due"),
            extra={
                **context,
                "can_amend": can_amend(reader),
                "can_order_further_work": can_order(reader),
                "can_follow_further_work": can_add_addendum(reader),
                "whose": pathologist_label(whose) if whose else "",
                "whose_inactive": whose is not None and not whose.is_active,
                "own": own,
                "narrowed": narrowed,
                "whose_url": whose_url,
                # Second reviews waiting for the reader's own reply, and those they have to close
                # (signout.second_review).
                "asked": asked_of(reader) if own else [],
                "to_close": closing_rows(reader) if own else [],
            },
            present=present_rows,
        )


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def unassigned(request):
    """Open cases that need a pathologist: none assigned, or one who cannot take cases now."""
    with one_reading():
        reader = reading_account(request)
        roles, context = _list_context(request, reader)
        if not roles["user_roles"].intersection(LIST_ROLES):
            raise PermissionDenied("Your role does not permit this action.")
        return list_response(
            request,
            queryset=unassigned_rows(reader),
            columns=LIST_COLUMNS,
            default_sort="priority",
            form_class=UnassignedFilter,
            **LIST_FILTERS,
            template="signout/unassigned.html",
            title="Unassigned cases",
            placeholder="Case number",
            inline=("group",),
            more=("case_type", "priority", "ahead", "due"),
            extra=context,
            present=present_rows,
        )


# --- A case's review page -----------------------------------------------------------------------


def _reading(request, pk):
    """The reader, the case's facts and its assignments, read together. A case the reader may not
    open answers 404."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    history = assignment_history(reader, pk)
    return reader, facts, history


def _page_url(pk):
    return reverse("signout:case", kwargs={"pk": pk})


def _section(reader):
    """The list a case's pages lead back to: the Worklist for those who read it, Cases for the
    other staff roles, who open a case's review page from the case. Read in the page's reading."""
    if has_role(reader, *LIST_ROLES):
        return ("Worklist", reverse("signout:worklist"))
    return ("Cases", reverse("cases:list"))


def _crumbs(facts, section, current=None):
    crumbs = [section, (facts.number, _page_url(facts.pk))]
    if current:
        crumbs.append((current, None))
    else:
        crumbs[-1] = (facts.number, None)
    return crumbs


def _note(facts):
    """The case a notice is about, marked when it is a demonstration record."""
    return f"Case {case_label(facts.number, facts.is_demonstration)}."


@handles_patient_information
@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def case_page(request, pk):
    with one_reading():
        reader, facts, history = _reading(request, pk)
        check_previous_open(request, reader, pk)
        roles = menu_reading(request, reader)
        current = current_of(history)
        can_take = is_pathologist(own_roles(reader))
        open_case = is_open(reader, pk)
        work = _work(reader, facts, roles, open_case, current, can_take)
        signing = _signing(reader, facts, open_case, can_take)
        context = {
            "page_title": facts.number,
            "crumbs": _crumbs(facts, _section(reader)),
            "case": facts,
            "ready": facts.status == READY_FOR_REVIEW,
            "history": history,
            "current": current,
            "open_case": open_case,
            "can_read_calls": can_log(reader),
            "consultation_review": consultation_review(request, reader, facts)
            if work["read_drafts"]
            else None,
            "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
            "can_assign": open_case and bool(roles["user_roles"].intersection(ASSIGN_ROLES)),
            "can_take": open_case
            and can_take
            and (current is None or current.pathologist_pk != reader.pk),
            "mine": current is not None and current.pathologist_pk == reader.pk,
            **work,
            **signing,
            **review_history(
                request, reader, facts, may_order=work["assigned_to_reader"] or signing["may_add"]
            ),
            **roles,
        }
        context.update(_reviews(reader, facts, context))
        context.update(_header(context))
        recorded = (
            recorded_link_index(reader, pk)
            if can_take and context["mine"] and context["viewer"]
            else None
        )
    context.update(recorded_link_panel(request, reader, recorded))
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "signout/case.html", context)


# The page header shows at most this many secondary actions; the rest go in More
# (docs/ui-standards.md section 4).
HEADER_SECONDARY = 3


def _header(context):
    """The review page's header actions, from the page's context: the one primary action, by this
    order: Sign out (the case's pathologist, when the sign-out's rules allow it), Add a diagnosis
    (the case's pathologist, while a part has none), Take this case (a case
    nobody has, for a pathologist), Assign or Reassign (for those who assign), Take over (a
    colleague's case, for a pathologist); then the secondary actions, the first three shown and
    the rest in More."""
    pk = context["case"].pk
    current = context["current"]
    assign = reverse("signout:assign", args=[pk])
    secondary = []
    if context.get("can_sign"):
        primary = "sign"
        if context["can_assign"]:
            secondary.append(("Reassign", assign))
    elif context["can_draft"] and context["uncovered"]:
        primary = "draft"
        if context["can_assign"]:
            secondary.append(("Reassign" if current else "Assign", assign))
    elif context["can_take"] and current is None:
        primary = "take"
        if context["can_assign"]:
            secondary.append(("Assign", assign))
    elif context["can_assign"]:
        primary = "assign"
        if context["can_take"] and current is not None:
            secondary.append(("Take over", reverse("signout:take", args=[pk])))
    elif context["can_take"] and current is not None:
        primary = "take_over"
    else:
        primary = None
    facts = context["case"]
    if (
        context["read_drafts"]
        and not context.get("signed_version")
        and not facts.gynecology_workflow
    ):
        secondary.append(("Preview the report", reverse("signout:preview", args=[pk])))
    if facts.gynecology_workflow and set(REVIEW_ROLES).intersection(context["user_roles"]):
        secondary.append(("Gynecologic screening", reverse("cytology:gynecology", args=[pk])))
    secondary.append(("Case", reverse("cases:detail", args=[pk])))
    if facts.cytology_workflow or facts.gynecology_workflow or facts.status != "accessioned":
        secondary.append(("Slides", reverse("histology:slides", args=[pk])))
    if context["can_read_calls"]:
        secondary.append(("Call log", reverse("reports:call_log", args=[pk])))
    return {
        "header_primary": primary,
        "header_secondary": secondary[:HEADER_SECONDARY],
        "header_more": secondary[HEADER_SECONDARY:],
    }


def _work(reader, facts, roles, open_case, current, can_take):
    """What the review page shows beside the drafts, read in the page's reading: each part with
    its gross description, blocks and slides; the drafts with their wording and their history for
    those who read drafts, and for anyone else only which parts the drafts cover (no column of
    their wording is read); whether the reader may draft (the case's pathologist, on an open
    case)."""
    pk = facts.pk
    parts = part_rows(reader, pk)
    statuses = part_statuses(reader, pk)
    grossings = part_grossings(reader, pk)
    blocks = case_blocks(reader, pk)
    slides = with_images(case_slides(reader, pk))
    readers = can_read_drafts(roles["user_roles"])
    drafts = case_drafts(reader, pk) if readers else draft_coverage(reader, pk)
    covered = {part_pk for draft in drafts for part_pk in draft.part_pks}
    assigned_to_reader = (
        open_case and can_take and current is not None and current.pathologist_pk == reader.pk
    )
    may_draft = assigned_to_reader and may_diagnose(facts, roles["user_capabilities"])
    marker_rows = (
        marker_selectors.review_outputs(
            facts, roles=roles["user_roles"], may_edit=assigned_to_reader
        )
        if slides
        else ()
    )
    return {
        "cytology_review": cytology_review(reader, facts, slides=slides),
        "intraoperative": intraoperative_summary(
            reader, facts, roles["user_roles"], statuses, assigned_to_reader=assigned_to_reader
        ),
        "frozen_blocks": frozen_block_ids(reader, pk)
        if blocks and facts.intraoperative_count
        else (),
        "work_parts": [
            {
                "part": part,
                "grossing": grossings.get(part.pk),
                "blocks": [block for block in blocks if block.part_pk == part.pk],
                "slides": [slide for slide in slides if slide.part_pk == part.pk],
                "rejected": statuses[part.pk].rejected,
                "covered": part.pk in covered,
            }
            for part in parts
        ],
        "read_drafts": readers,
        "marker_rows": marker_rows,
        "has_marker_results": any(row.history for row in marker_rows),
        "drafts": drafts if readers else [],
        "draft_count": len(drafts),
        "draft_history": draft_history(reader, pk) if readers else [],
        "assigned_to_reader": assigned_to_reader,
        "can_draft": may_draft,
        "removals": removal_confirmations(reader, facts, drafts) if may_draft else (),
        "uncovered": [
            part for part in parts if part.pk not in covered and not statuses[part.pk].rejected
        ],
        "holding": any(status.holding for status in statuses.values()),
    }


def _reviews(reader, facts, context):
    """The case's second reviews for those who read drafts, and whether the reader may ask for
    one: the case's pathologist on an open case with a draft (signout.second_review)."""
    if not context["read_drafts"] or facts.gynecology_workflow:
        return {"show_reviews": False}
    return {
        "show_reviews": True,
        "reviews": case_reviews(reader, facts.pk),
        "can_ask": context["assigned_to_reader"] and bool(context["drafts"]),
        "reader_pk": reader.pk,
    }


def _signing(reader, facts, open_case, can_take):
    """The case's report versions, and for a pathologist on an open case whether they may sign it
    out now or why not (reports.selectors.signing_blockers, the sign-out's own rules), read in the
    page's reading."""
    versions = case_versions(reader, facts.pk)
    blockers = ()
    if facts.gynecology_workflow:
        blockers = (GYNECOLOGY_UNAVAILABLE,)
    elif open_case and can_take and not versions:
        blockers = signing_blockers(reader, facts.pk)
    return {
        "versions": versions,
        "signed_version": versions[0] if versions else None,
        "latest_version": versions[-1] if len(versions) > 1 else None,
        "may_add": bool(versions) and can_add_addendum(reader),
        "can_sign": open_case and can_take and not versions and not blockers,
        "sign_blockers": blockers,
    }


def _errors(form, exc):
    """The refusal's messages on the form, each once: an entry's under its field, the rest at the
    top."""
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


def _posted_seen(request):
    """The assignment the posted page showed (`seen`), or None when it is not a claim the page
    writes: the form decides the page's shape from it, not from the case as it is now."""
    text = request.POST.get("seen", "")
    if not (text.isascii() and text.isdigit() and 1 <= len(text) <= 19):
        return None
    number = int(text)
    return number if number <= 2**63 - 1 else None


def _state(current):
    """The case's assignment in words, from a page's reading (AssignmentFacts or None)."""
    if current is None:
        return "it has no pathologist"
    when = timezone.localtime(current.assigned_at).strftime("%Y-%m-%d %H:%M")
    if current.taken:
        return f"{current.pathologist} took it at {when}"
    return f"{current.assigned_by} assigned it to {current.pathologist} at {when}"


MOVED_TEXT = (
    "This case's assignment changed after this page was drawn: {state}. Nothing was saved; check "
    "the case and try again."
)


def _form(form_class, data, current, **kwargs):
    """The form for a page whose reading shows `current`, its picker read now (in that reading)."""
    form = form_class(data, reassigning=current is not None, **kwargs)
    if "pathologist" in form.fields:
        freeze_choices(form, "pathologist")
    return form


def _assignment_page(
    request, pk, *, form_class, title_for, service, permitted, done, refuse_get=None
):
    """The assign and take pages. The page, its note and its form are drawn from one reading. A
    posted form has the shape of the page it came from (with a reason field when that page showed
    an assignment). A save refused is drawn again from one reading taken after the attempt: what
    the person typed, the claim (`seen`) set to that reading's assignment, and, when the case's
    assignment is not the one the posted page showed, a warning naming the assignment that same
    reading shows."""
    with one_reading():
        reader, facts, history = _reading(request, pk)
        permitted(reader)
        current = current_of(history)
        open_case = is_open(reader, pk)
        section = _section(reader)
        if request.method == "GET" and open_case:
            form = _form(
                form_class,
                None,
                current,
                initial={"seen": current.pk if current else 0},
            )
    if not open_case:
        messages.info(request, f"{NOT_OPEN_NOTICE} {_note(facts)}")
        return redirect(_page_url(pk))
    if (
        request.method == "GET"
        and refuse_get is not None
        and (notice := refuse_get(reader, current))
    ):
        messages.info(request, f"{notice} {_note(facts)}")
        return redirect(_page_url(pk))
    if request.method == "POST":
        seen_posted = _posted_seen(request)
        shape = current if seen_posted is None else (seen_posted or None)
        posted = form_class(request.POST, reassigning=shape is not None)
        refused = None
        if posted.is_valid():
            data = posted.cleaned_data
            reason = data["reason"] if "reason" in posted.fields else request.POST.get("reason", "")
            try:
                made = service(
                    actor=request.user,
                    case_id=pk,
                    seen=data["seen"] or None,
                    data={**data, "reason": reason},
                )
            except ValidationError as exc:
                refused = exc
            else:
                messages.success(request, f"{done(made)} {_note(facts)}")
                return redirect(_page_url(pk))
        with one_reading():
            reader, facts, history = _reading(request, pk)
            permitted(reader)
            current = current_of(history)
            section = _section(reader)
            data = request.POST.copy()
            data["seen"] = str(current.pk if current else 0)
            form = _form(form_class, data, current)
            form.is_valid()
        form._errors = ErrorDict()
        for name, errors in posted.errors.items():
            if name == "seen":
                continue
            for error in errors:
                form.add_error(name if name in form.fields else None, error)
        moved = seen_posted is None or (seen_posted or None) != (current.pk if current else None)
        if refused is not None:
            if hasattr(refused, "error_dict"):
                _errors(form, refused)
            else:
                for error in refused.error_list:
                    if error.code != "moved":  # said below, from this reading
                        form.add_error(None, error)
        if moved:
            if seen_posted is None:
                form.add_error(None, "This form is out of date: check the case and try again.")
            else:
                form.add_error(None, MOVED_TEXT.format(state=_state(current)))
    title, submit_label = title_for(facts, current)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "signout/assignment_form.html",
        {
            "page_title": title,
            "crumbs": _crumbs(facts, section, title),
            "case": facts,
            "ready": facts.status == READY_FOR_REVIEW,
            "current": current,
            "form": form,
            "cancel_url": _page_url(pk),
            "submit_label": submit_label,
            "note": _state_note(current),
            "taking": form_class is TakeForm,
        },
    )


NOT_OPEN_NOTICE = "This case is past review: its pathologist is no longer changed here."


def _require_assigner(reader):
    if not has_role(reader, *ASSIGN_ROLES):
        raise PermissionDenied("Your role does not permit this action.")


def _require_taker(reader):
    if not is_pathologist(own_roles(reader)):
        raise PermissionDenied("Only an account that holds the Pathologist role takes a case.")


def _state_note(current):
    """The case's assignment as the page shows it, in the form's note."""
    if current is None:
        return "No pathologist is assigned yet."
    when = timezone.localtime(current.assigned_at).strftime("%Y-%m-%d %H:%M")
    if current.taken:
        return f"Now: {current.pathologist} took the case at {when}. A reason is required."
    return (
        f"Now: {current.assigned_by} assigned it to {current.pathologist} at {when}. A reason is "
        "required."
    )


def _yours_already(reader, current):
    if current is not None and current.pathologist_pk == reader.pk:
        return "This case is assigned to you already."
    return None


def _assign(*, actor, case_id, seen, data):
    return assign_case(
        actor=actor,
        case_id=case_id,
        pathologist=data["pathologist"],
        seen=seen,
        reason=data.get("reason", ""),
    )


def _take(*, actor, case_id, seen, data):
    return take_case(actor=actor, case_id=case_id, seen=seen, reason=data.get("reason", ""))


def _assigned_text(made):
    if made.replaces_id:
        return f"Reassigned to {pathologist_label(made.pathologist)}."
    return f"Assigned to {pathologist_label(made.pathologist)}."


def _taken_text(made):
    return "You took over this case." if made.replaces_id else "You took this case."


@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def assign(request, pk):
    return _assignment_page(
        request,
        pk,
        form_class=AssignForm,
        title_for=lambda facts, current: (
            (f"Reassign {facts.number}", "Reassign")
            if current
            else (f"Assign {facts.number}", "Assign")
        ),
        service=_assign,
        permitted=_require_assigner,
        done=_assigned_text,
    )


@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def take(request, pk):
    return _assignment_page(
        request,
        pk,
        form_class=TakeForm,
        title_for=lambda facts, current: (
            (f"Take over {facts.number}", "Take over")
            if current
            else (f"Take {facts.number}", "Take this case")
        ),
        service=_take,
        permitted=_require_taker,
        done=_taken_text,
        refuse_get=_yours_already,
    )


@require_POST
@transaction.non_atomic_requests
@login_required
def take_from_list(request, pk):
    """Take a case nobody has from the unassigned list, in one step: the row carries the
    assignment it showed (none), and a case taken or assigned meanwhile is refused."""
    with one_reading():
        reader, facts, _history = _reading(request, pk)
        _require_taker(reader)
    form = TakeForm(request.POST, reassigning=False)
    back = reverse("signout:unassigned")
    if not form.is_valid() or form.cleaned_data["seen"] != 0:
        messages.error(request, f"Open the case to take it over. {_note(facts)}")
        return redirect(_page_url(pk))
    try:
        take_case(actor=request.user, case_id=pk, seen=None)
    except ValidationError as exc:
        for error in exc.messages:
            messages.error(request, f"{error} {_note(facts)}")
    else:
        messages.success(request, f"You took this case. {_note(facts)}")
    return redirect(back)
