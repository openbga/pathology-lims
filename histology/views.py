"""Staff pages of the grossing bench: the Grossing queue, a case's Grossing page, and the forms
that gross a part, add blocks to it, correct its gross description, add gross photographs and
withdraw a block. No portal page.

Every staff role reads the queue and a case's grossing page, as it reads the case
(cases.selectors.readable_cases). Pathologists, pathologists' assistants and supervisors change
them (histology.permissions; histology.services checks again on the account as it holds it).

Patient information. The grossing page names the patient by number, with the sex and age the case
copied, and shows the clinical history and the parts, for every staff role; a holder of Can view
patient information reveals the patient's name there, one reveal at a time (patients:reveal),
and a container label (cases:container-label). Opening the grossing page, or a form that shows the
case's clinical information, is noted (core.access, kind "record"). The queue shows no patient.

Every address names the case and the part or block within it; a part or block of another case
answers as not found, and the service refuses it again under its locks.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.roles import PATIENT_CAPABILITY, ROLES
from attachments.services import may_withdraw
from cases.closing import refuses_closed
from cases.forms import quiet, quiet_formset
from cases.models import Case, Part
from cases.selectors import case_facts, part_rows, readable_cases
from cases.status import is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import limit_text, menu_reading
from core.lists import list_response
from core.models import AccessKind, AuditEvent, Lab
from intraoperative.selectors import frozen_block_ids
from labels.permissions import can_print
from referrals.guards import RETURN_FIRST
from requisitions.selectors import part_statuses
from snippets.models import Target
from snippets.selectors import editor_snippets

from .forms import (
    AddBlocksForm,
    CorrectionForm,
    GrossingForm,
    PhotographsForm,
    WithdrawForm,
    blocks_formset,
    with_added_row,
)
from .models import Submission
from .permissions import GROSS_ROLES, require_grosser
from .queues import grossing_filters
from .selectors import (
    case_blocks,
    grossing_queue,
    next_block_number,
    part_grossings,
)
from .services import (
    PROCEDURE_CHANGED,
    PROCEDURE_CHANGED_CODE,
    REVIEW_PROCEDURE,
    add_blocks,
    add_photographs,
    correct_grossing,
    gross_part,
    withdraw_block,
)

QUEUE_COLUMNS = {
    # In issue order, as the case list sorts them: a sequence past six digits sorts after 999999.
    "number": ("case_type__prefix", "year", "sequence"),
    "received": "received_at",
    "type": "case_type__name",
    "client": "client__name",
    "priority": "queue_rank",
    "to_gross": "to_gross",
}


def _formset_errors(form, formset):
    """The formset's own errors (an empty block row between filled ones) shown with the form's:
    the page's error summary lists the form's."""
    for error in formset.non_form_errors():
        form.add_error(None, error)


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _case_url(pk):
    return reverse("histology:case", kwargs={"pk": pk})


# --- The queue ----------------------------------------------------------------------------------


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def queue(request):
    with one_reading():
        reader = reading_account(request)
        readable_cases(reader)  # a portal or role-less account is refused here
        lab = Lab.objects.filter(pk=1).first()
        limit = lab.fixative_limit_hours if lab else None
        # In fixative longer than the limit is offered once the laboratory has set the limit, and
        # shown with its error when an address asks for it while there is none.
        asked = limit is not None or bool(request.GET.get("fixative"))
        inline = ("case_type", "priority", "ahead", *(("fixative",) if asked else ()))
        return list_response(
            request,
            queryset=grossing_queue(reader),
            columns=QUEUE_COLUMNS,
            default_sort="priority",
            template="histology/queue.html",
            title="Grossing",
            placeholder="Case number",
            inline=inline,
            extra={**menu_reading(request, reader), "fixative_limit": limit},
            **grossing_filters(
                fixative_limit=limit, now=timezone.now(), limit_text=limit_text(lab)
            ),
        )


# --- A case's grossing page ---------------------------------------------------------------------


def _history(parts, grossings, blocks):
    """The grossing history of the case: its grossing records' events, its blocks' and its gross
    photographs', oldest first."""
    from attachments.models import Attachment

    letters = {part.pk: part.designator for part in parts}
    designators = {str(row.pk): letters.get(row.part_pk, "") for row in grossings.values()}
    codes = {str(block.pk): block.code for block in blocks}
    files = {
        str(pk)
        for pk in Attachment.objects.filter(
            owner_type="histology.grossing",
            owner_id__in=list(designators),
        ).values_list("pk", flat=True)
    }
    events = (
        (
            AuditEvent.objects.filter(
                object_type="histology.grossing", object_id__in=list(designators)
            )
            | AuditEvent.objects.filter(object_type="histology.block", object_id__in=list(codes))
            | AuditEvent.objects.filter(
                object_type="attachments.attachment", object_id__in=list(files)
            )
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    titles = {
        "grossing.recorded": "Part {part} grossed",
        "grossing.corrected": "Gross description of part {part} corrected",
        "block.created": "Block {block} created",
        "block.withdrawn": "Block {block} withdrawn",
        "attachment.added": "Gross photograph added",
        "attachment.withdrawn": "Gross photograph withdrawn",
    }
    history = []
    for event in events:
        part = designators.get(event.object_id, "")
        title = titles.get(event.action, event.action.replace(".", " ").capitalize()).format(
            part=part, block=codes.get(event.object_id, "")
        )
        history.append(
            {
                "title": title,
                "occurred_at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
            }
        )
    return history


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def case_grossing(request, pk):
    # One reading for the access check and the whole page: facts, parts, blocks and history agree.
    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk)
        if facts is None or facts.gynecology_workflow:
            raise Http404("No such grossing case.")
        roles = menu_reading(request, reader)
        parts = part_rows(reader, pk)
        statuses = part_statuses(reader, pk)
        grossings = part_grossings(reader, pk)
        blocks = case_blocks(reader, pk)
        rows = []
        for part in parts:
            rows.append(
                {
                    "part": part,
                    "status": statuses[part.pk],
                    "grossing": grossings.get(part.pk),
                    "blocks": [block for block in blocks if block.part_pk == part.pk],
                }
            )
        remaining = [p for p in parts if p.containers is not None and not statuses[p.pk].rejected]
        context = {
            "page_title": f"Grossing · {facts.number}",
            "list_url": reverse("histology:queue"),
            "case": facts,
            "rows": rows,
            "cytology": facts.cytology_workflow,
            "frozen_blocks": frozen_block_ids(reader, pk)
            if blocks and facts.intraoperative_count
            else (),
            "to_gross": sum(not statuses[p.pk].grossed for p in remaining),
            "remaining_parts": len(remaining),
            "holding": any(row.holding for row in statuses.values()),
            # A laboratory role and Can view patient information, from the page's one reading.
            "viewer": bool(set(roles["user_roles"]) & set(ROLES))
            and PATIENT_CAPABILITY in roles["user_capabilities"],
            # A closed case takes no work (cases.services): its page offers none.
            "closed": is_closed(facts.status),
            "can_print_labels": can_print(reader)
            and not is_closed(facts.status)
            and (not facts.consultation_workflow or bool(remaining)),
            "can_gross": bool(roles["user_roles"].intersection(GROSS_ROLES))
            and not is_closed(facts.status),
            "can_withdraw_files": may_withdraw(reader),
            "not_submitted": Submission.NONE,
            "history": _history(parts, grossings, blocks),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "histology/case_grossing.html", context)


# --- Forms --------------------------------------------------------------------------------------


def _part_context(request, pk, part_pk):
    """For a form page: the case's facts and the part's row, read in one reading, or 404 when the
    part is not a part of that case."""
    with one_reading():
        reader = reading_account(request)
        require_grosser(reader)
        facts = case_facts(reader, pk)
        if facts is None or facts.gynecology_workflow:
            raise Http404("No such grossing case.")
        part = next((row for row in part_rows(reader, pk) if row.pk == part_pk), None)
        if part is None or part.containers is None:
            raise Http404("No such part in this case.")
        grossing = part_grossings(reader, pk).get(part_pk)
        first = next_block_number(reader, pk, part_pk)
        status = part_statuses(reader, pk)[part.pk]
    return facts, part, grossing, first, status


def _material_block(status, *, new_gross_work=False):
    if status.rejected:
        return "This part was rejected. It takes no further work."
    if new_gross_work and status.holding:
        return "A requisition hold prevents grossing or adding blocks to this part."
    return ""


def _refused_material(request, exc, pk, part_pk, *, new_gross_work=False):
    if getattr(exc, "code", None) not in ("held", "rejected"):
        return ""
    _facts, _part, _grossing, _first, status = _part_context(request, pk, part_pk)
    return _material_block(status, new_gross_work=new_gross_work)


def _gross_editor(request, case_id, part_id, *, include_snippets, new_gross_work=False):
    """Read the part, its work restrictions and its eligible text together."""
    with one_reading():
        facts, part, grossing, first, status = _part_context(request, case_id, part_id)
        blocked = _material_block(status, new_gross_work=new_gross_work)
        procedure_id, choices = None, {}
        if include_snippets and not blocked:
            procedure_id = (
                Part.objects.filter(pk=part.pk, case_id=facts.pk)
                .values_list("procedure_id", flat=True)
                .get()
            )
            choices = editor_snippets(request.user, (Target.GROSS,), procedure_id=procedure_id).get(
                Target.GROSS, {}
            )
    return facts, part, grossing, blocked, procedure_id or 0, choices, first


def _refresh_first_number(form, first):
    """Keep each row's note with its refreshed label, including on Add block."""
    field = "first_number"
    shown = form[field].value() or "1"
    form.data = form.data.copy()
    form.data[field] = str(first)
    invalid = form.errors.pop(field, None)
    if invalid or (shown != str(first) and not form.has_error(NON_FIELD_ERRORS, "blocks_changed")):
        form.add_error(None, "Check the current block numbers below before saving again.")


def _refresh_procedure(form, procedure_id):
    """Draw a fresh procedure claim while keeping the posted fields and their errors."""
    field = "expected_procedure_id"
    shown = form[field].value()
    if shown == str(procedure_id):
        return
    form.data = form.data.copy()
    form.data[field] = str(procedure_id)
    invalid = form.errors.pop(field, None)
    if invalid or not shown:
        form.add_error(None, f"This form could not confirm the procedure. {REVIEW_PROCEDURE}")
    elif not form.has_error(NON_FIELD_ERRORS, PROCEDURE_CHANGED_CODE):
        form.add_error(None, f"{PROCEDURE_CHANGED} {REVIEW_PROCEDURE}")


def _crumbs(facts, current):
    return [
        ("Grossing", reverse("histology:queue")),
        (facts.number, _case_url(facts.pk)),
        (current, None),
    ]


def _render_form(request, template, facts, part, title, context, *, blocked=""):
    if "formset" in context:
        # Each row named by the number its block will take (A1, A2 ...).
        for index, row in enumerate(context["formset"].forms):
            row.code = f"{part.designator}{context['first'] + index}"
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(
        request,
        template,
        {
            "page_title": title,
            "case": facts,
            "part": part,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _case_url(facts.pk),
            "blocked": blocked,
            **context,
        },
    )


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def gross(request, pk, part_pk):
    facts, part, grossing, blocked, procedure_id, choices, first = _gross_editor(
        request, pk, part_pk, include_snippets=request.method == "GET", new_gross_work=True
    )
    if not blocked and grossing is not None and request.method == "GET":
        messages.info(request, f"Part {part.designator} is grossed already.")
        return redirect(_case_url(pk))
    if request.method == "POST":
        if blocked:
            form = quiet(GrossingForm(request.POST))
            formset = quiet_formset(blocks_formset(request.POST))
        elif "add_block" in request.POST:
            data = with_added_row(request.POST)
            form = quiet(GrossingForm(data))
            formset = quiet_formset(blocks_formset(data))
        else:
            form = GrossingForm(request.POST)
            formset = blocks_formset(request.POST)
            valid = form.is_valid() & formset.is_valid()  # both, so every error is shown
            _formset_errors(form, formset)
            if valid:
                try:
                    _grossing, made = gross_part(
                        actor=request.user,
                        case_id=pk,
                        part_id=part_pk,
                        expected_procedure_id=form.cleaned_data["expected_procedure_id"],
                        first_number=form.cleaned_data["first_number"] or 1,
                        blocks=formset.notes(),
                        **form.details(),
                    )
                except ValidationError as exc:
                    _errors(form, exc)
                else:
                    count = len(made)
                    messages.success(
                        request,
                        f"Part {part.designator} grossed"
                        + (f" with {count} block{'s' * (count != 1)}." if count else "."),
                    )
                    return redirect(_case_url(pk))
    else:
        form = GrossingForm(initial={"expected_procedure_id": procedure_id, "first_number": first})
        formset = blocks_formset(rows=1)
    if request.method == "POST":
        facts, part, grossing, blocked, procedure_id, choices, first = _gross_editor(
            request, pk, part_pk, include_snippets=True, new_gross_work=True
        )
        if not blocked:
            _refresh_procedure(form, procedure_id)
            _refresh_first_number(form, first)
    return _render_form(
        request,
        "histology/gross_form.html",
        facts,
        part,
        f"Gross part {part.designator}",
        {
            "form": form,
            "formset": formset,
            "first": first,
            "submit_label": "Save grossing",
            "gross_snippets": choices,
            "snippets_editable": not blocked,
        },
        blocked=blocked,
    )


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def blocks(request, pk, part_pk):
    facts, part, grossing, first, status = _part_context(request, pk, part_pk)
    blocked = _material_block(status, new_gross_work=True)
    if not blocked and grossing is None:
        raise Http404("This part is not grossed yet.")
    if not blocked and grossing.submission == Submission.NONE and request.method == "GET":
        messages.info(
            request,
            f"Part {part.designator} was recorded as not submitted. Correct its gross description "
            "before adding blocks.",
        )
        return redirect(_case_url(pk))
    if blocked and request.method == "POST":
        form = quiet(AddBlocksForm(request.POST))
        formset = quiet_formset(blocks_formset(request.POST))
    elif request.method == "GET":
        form = AddBlocksForm(initial={"first_number": first})
        formset = blocks_formset(rows=1)
    else:
        adding_row = "add_block" in request.POST
        data = with_added_row(request.POST) if adding_row else request.POST
        refused = None
        if not adding_row:
            form = AddBlocksForm(data)
            formset = blocks_formset(data)
            if form.is_valid() and formset.is_valid():
                try:
                    made = add_blocks(
                        actor=request.user,
                        case_id=pk,
                        part_id=part_pk,
                        first_number=form.cleaned_data["first_number"],
                        blocks=formset.notes(),
                    )
                except ValidationError as exc:
                    refused = exc
                    # Read again after the refusal: someone may have added blocks since the page
                    # read them above, and the rows are drawn under the numbers they would take.
                    first = next_block_number(request.user, pk, part_pk)
                else:
                    codes = ", ".join(f"{part.designator}{block.number}" for block in made)
                    messages.success(request, f"Blocks added to part {part.designator}: {codes}.")
                    return redirect(_case_url(pk))
        # Drawn again with the numbers the blocks would take now (`first`, read above). When they
        # moved on since the form was drawn, the page says so: the person checks the cassettes.
        moved = data.get("first_number") != str(first)
        if moved:
            data = data.copy()
            data["first_number"] = str(first)
        form = AddBlocksForm(data)
        formset = blocks_formset(data)
        if adding_row:
            quiet(form)
            quiet_formset(formset)
        else:
            form.is_valid()
            formset.is_valid()
            _formset_errors(form, formset)
        if refused is not None:
            _errors(form, refused)
            blocked = _refused_material(request, refused, pk, part_pk, new_gross_work=True)
        elif moved:
            form.add_error(
                None,
                f"Blocks were added to part {part.designator} meanwhile: the numbers below have "
                "moved on. Check the numbers on your cassettes.",
            )
    return _render_form(
        request,
        "histology/blocks_form.html",
        facts,
        part,
        f"Add blocks to part {part.designator}",
        {"form": form, "formset": formset, "first": first, "submit_label": "Add blocks"},
        blocked=blocked,
    )


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def correct(request, pk, part_pk):
    facts, part, grossing, blocked, procedure_id, choices, _first = _gross_editor(
        request, pk, part_pk, include_snippets=request.method == "GET"
    )
    if grossing is None and not blocked:
        raise Http404("This part is not grossed yet.")
    if request.method == "POST":
        form = CorrectionForm(request.POST)
        if blocked:
            quiet(form)
        elif form.is_valid():
            try:
                correct_grossing(
                    actor=request.user,
                    case_id=pk,
                    part_id=part_pk,
                    expected_procedure_id=form.cleaned_data["expected_procedure_id"],
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                    **form.details(),
                )
            except ValidationError as exc:
                _errors(form, exc)
            else:
                messages.success(request, f"Gross description of part {part.designator} corrected.")
                return redirect(_case_url(pk))
    elif grossing is None:
        form = CorrectionForm()
    else:
        form = CorrectionForm(
            initial={
                "description": grossing.description,
                "submission": grossing.submission,
                "tissue_kept": "yes" if grossing.tissue_kept else "no",
                "inking": grossing.inking,
                "decalcification": grossing.decalcification,
                "expected_procedure_id": procedure_id,
                "expected_revision": grossing.revision,
            }
        )
    if request.method == "POST":
        facts, part, grossing, blocked, procedure_id, choices, _first = _gross_editor(
            request, pk, part_pk, include_snippets=True
        )
        if not blocked:
            _refresh_procedure(form, procedure_id)
    return _render_form(
        request,
        "histology/correct_form.html",
        facts,
        part,
        f"Correct the gross description of part {part.designator}",
        {
            "form": form,
            "grossing": grossing,
            "submit_label": "Save correction",
            "gross_snippets": choices,
            "snippets_editable": not blocked,
        },
        blocked=blocked,
    )


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def photographs(request, pk, part_pk):
    facts, part, grossing, _first, status = _part_context(request, pk, part_pk)
    blocked = _material_block(status)
    if grossing is None and not blocked:
        raise Http404("This part is not grossed yet.")
    form = PhotographsForm(request.POST or None, request.FILES or None)
    if blocked and request.method == "POST":
        quiet(form)
    elif request.method == "POST" and form.is_valid():
        try:
            added = add_photographs(
                actor=request.user, case_id=pk, part_id=part_pk, files=form.cleaned_data["files"]
            )
        except ValidationError as exc:
            _errors(form, exc)
            blocked = _refused_material(request, exc, pk, part_pk)
        else:
            count = len(added)
            messages.success(
                request,
                f"{count} photograph{'s' * (count != 1)} added to part {part.designator}.",
            )
            return redirect(_case_url(pk))
    return _render_form(
        request,
        "histology/photographs_form.html",
        facts,
        part,
        f"Add gross photographs to part {part.designator}",
        {"form": form, "submit_label": "Add photographs"},
        blocked=blocked,
    )


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def withdraw(request, pk, block_pk):
    with one_reading():
        reader = reading_account(request)
        require_grosser(reader)
        facts = case_facts(reader, pk)
        if facts is None or facts.gynecology_workflow:
            raise Http404("No such grossing case.")
        block = next((row for row in case_blocks(reader, pk) if row.pk == block_pk), None)
        if block is None:
            raise Http404("No such block in this case.")
    out = block.out
    blocked = (
        "This block is from a rejected part. It takes no further work."
        if block.part_rejected
        else RETURN_FIRST
        if out
        else ""
    )
    if not blocked and block.withdrawn and request.method == "GET":
        messages.info(request, f"Block {block.code} is withdrawn already.")
        return redirect(_case_url(pk))
    if request.method == "POST":
        form = WithdrawForm(request.POST)
        if blocked:
            quiet(form)
        elif form.is_valid():
            try:
                withdraw_block(
                    actor=request.user,
                    case_id=pk,
                    block_id=block_pk,
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                _errors(form, exc)
                if getattr(exc, "code", None) == "out":
                    out = True
                    blocked = RETURN_FIRST
                else:
                    blocked = _refused_material(request, exc, pk, block.part_pk)
            else:
                messages.success(request, f"Block {block.code} withdrawn.")
                return redirect(_case_url(pk))
    else:
        form = WithdrawForm(initial={"expected_revision": block.revision})
    title = f"Withdraw block {block.code}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/withdraw_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": block,
            "form": form,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _case_url(pk),
            "submit_label": "Withdraw block",
            "out": out,
            "blocked": blocked,
        },
    )
