"""Scoped staff readings and focused Cytology actions."""

from dataclasses import dataclass, field
from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404, HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.permissions import can_accession
from cases.selectors import case_facts
from cases.status import CANCELLED, is_closed
from catalog.models import StainRevision
from catalog.selectors import offered_stains
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.signoffs import name_of
from histology.cytology import preparation_options, record_cell_block, record_direct
from histology.models import block_code, slide_code
from histology.selectors import case_slides
from requisitions.selectors import part_statuses

from .forms import CellBlockForm, DirectForm, PartDetailsForm, ScreeningForm
from .parts import part_records, record_part
from .permissions import can_screen, require_reviewer, require_screener
from .screening import preparations, record_screening

CASE = "cytology:case"
PART = "cytology:part"
PREPARATION = "cytology:preparation"
CLOSED = "The case is closed."
REJECTED = "A rejected part takes no new work."
SOURCE = "Correct the part source on the case first."
NO_STAINS = "The stain catalog has no active revision to choose."
STALE = (
    "The case, its work, or the choices changed. Nothing was saved. "
    "Reopen the action to review the current details."
)
PART_RECORD = "Record part details"
PART_CORRECT = "Correct part details"
DIRECT = "Record direct preparation"
CELL_BLOCK = "Record cell block"
SCREEN = "Record screening"
SCREEN_AGAIN = "Record another screening"
SCREEN_CORRECT = "Correct screening notes"
SCREEN_VOID = "Void screening"
SCREEN_ACTIONS = {
    "screen": (SCREEN, "evidence", "Screening recorded."),
    "correct": (SCREEN_CORRECT, "correction_evidence", "Screening notes corrected."),
    "void": (SCREEN_VOID, "void_evidence", "Screening voided."),
}


def _read_case(request, pk, require_role=require_reviewer):
    reader = reading_account(request)
    require_role(reader)
    facts = case_facts(reader, pk, records=True)
    if facts is None or not facts.cytology_workflow:
        raise Http404("No such Cytology case.")
    return reader, facts


def _part(reader, facts, part_pk):
    for part in part_records(reader, facts.pk):
        if part.part_id == part_pk:
            return part
    raise Http404("No such part on this Cytology case.")


def _preparation(reader, facts, kind, material_pk):
    if kind not in ("slide", "block"):
        raise Http404("Choose a direct slide or cell block.")
    for row in preparations(reader, facts.pk):
        if (row.slide_id if kind == "slide" else row.block_id) == material_pk:
            return row
    raise Http404("No such preparation on this Cytology case.")


def _prep_args(case_id, row):
    return (case_id, "slide", row.slide_id) if row.slide_id else (case_id, "block", row.block_id)


def _context(request, reader, facts, title, *trail, at_case=False):
    case_url = reverse("cases:detail", args=[facts.pk])
    cytology_url = reverse(CASE, args=[facts.pk])
    crumbs = [("Cases", reverse("cases:list")), (facts.number, case_url)]
    if not at_case:
        crumbs.append(("Cytology", cytology_url))
    return {
        "page_title": title,
        "crumbs": [*crumbs, *trail, (title, None)],
        "case_id": facts.pk,
        "case_status": facts.status_label,
        "case_number": facts.number,
        "case_url": case_url,
        "cytology_url": cytology_url,
        "demonstration": facts.is_demonstration,
        "closed": is_closed(facts.status),
        "can_screen": can_screen(reader),
        **menu_reading(request, reader),
    }


def _render(request, facts, template, context, *, status=200):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, f"cytology/{template}.html", context, status=status)


def _pagination_params(request, *keys):
    # The shared pager carries other query arguments forward. Keep only this page's numeric
    # cursors so an unsupported parameter cannot appear in a generated link.
    query = QueryDict(mutable=True)
    for key in keys:
        values = request.GET.getlist(key)
        if (
            len(values) == 1
            and values[0].isascii()
            and values[0].isdecimal()
            and len(values[0]) <= 9
        ):
            query[key] = values[0]
    request.GET = query


def _page(request, records, key="page"):
    return Paginator(records, 12).get_page(request.GET.get(key))


def _stain_choices():
    latest = StainRevision.objects.filter(stain_id=OuterRef("pk")).order_by("-sequence")
    rows = (
        offered_stains()
        .annotate(
            revision_id=Subquery(latest.values("pk")[:1]),
            sequence=Subquery(latest.values("sequence")[:1]),
        )
        .values_list("revision_id", "name", "code", "sequence")
    )
    return tuple(
        (pk, f"{name} ({code}), revision {sequence}")
        for pk, name, code, sequence in rows
        if pk is not None
    )


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def case_page(request, pk):
    _pagination_params(request, "parts", "preparations")
    with one_reading():
        reader, facts = _read_case(request, pk)
        statuses = part_statuses(reader, pk)
        parts = part_records(reader, pk)
        material = preparations(reader, pk)
        rows = [(part, statuses[part.part_id]) for part in parts]
        material_rows = [(row, reverse(PREPARATION, args=_prep_args(pk, row))) for row in material]
        context = _context(request, reader, facts, "Cytology", at_case=True)
        context.update(
            parts=_page(request, rows, "parts"),
            material=_page(request, material_rows, "preparations"),
            holding=any(status.holding and not status.rejected for status in statuses.values()),
            pending=sum(row.pending for row in material),
            has_material=bool(material) and facts.status != CANCELLED,
        )
    return _render(request, facts, "case", context)


def _part_entry_block(facts, part):
    if is_closed(facts.status):
        return CLOSED
    if part.rejected:
        return REJECTED
    if not part.evidence:
        return SOURCE
    return ""


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def part_page(request, pk, part_pk):
    _pagination_params(request, "page")
    with one_reading():
        reader, facts = _read_case(request, pk)
        part = _part(reader, facts, part_pk)
        context = _context(request, reader, facts, f"Part {part.designator}")
        status = part_statuses(reader, pk)[part_pk]
        options = preparation_options(reader, pk).get(part_pk) if context["can_screen"] else None
        entry_label = PART_CORRECT if part.current else PART_RECORD
        entry_block = _part_entry_block(facts, part) if context["can_screen"] else ""
        direct_block = options.slide_reason if options else CLOSED
        if options and options.direct_evidence and not _stain_choices():
            direct_block = NO_STAINS
        context.update(
            part=part,
            holding=status.holding and not status.rejected,
            history=_page(request, part.history),
            can_correct_source=can_accession(reader) and not context["closed"],
            entry_label=entry_label,
            entry_block=entry_block,
            direct_block=direct_block,
            block_block=options.block_reason if options else CLOSED,
            next_slide=slide_code(part.designator, None, options.first_slide) if options else "",
            next_block=block_code(part.designator, options.first_block) if options else "",
        )
    return _render(request, facts, "part", context)


def _screen_actions(pk, row, actor_id):
    authorship = row.current and row.current.recorded_by_id == actor_id
    actions = ("void", "correct") if authorship else ("screen",)
    result = []
    for action in actions:
        title, evidence, _ = SCREEN_ACTIONS[action]
        if action == "screen" and row.head:
            title = SCREEN_AGAIN
        url = (
            reverse("cytology:screening-action", args=(*_prep_args(pk, row), action))
            if getattr(row, evidence)
            else ""
        )
        result.append((title, url, action))
    return result


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def preparation_page(request, pk, kind, material_pk):
    _pagination_params(request, "page", "slides")
    with one_reading():
        reader, facts = _read_case(request, pk)
        row = _preparation(reader, facts, kind, material_pk)
        part = _part(reader, facts, row.part_id)
        context = _context(request, reader, facts, row.code)
        related = ()
        if row.block_id and facts.status != CANCELLED:
            checked = {slide.slide_id for slide in row.slides}
            related = tuple(
                slide
                for slide in case_slides(reader, pk)
                if slide.block_pk == row.block_id and slide.pk not in checked
            )
        context.update(
            preparation=row,
            part=part,
            history=_page(request, row.history),
            excluded=_page(request, related, "slides"),
            screen_actions=_screen_actions(pk, row, reader.pk) if context["can_screen"] else (),
            holding=part_statuses(reader, pk)[part.part_id].holding and not part.rejected,
            bench_links=facts.status != CANCELLED,
        )
    return _render(request, facts, "preparation", context)


@dataclass
class _Action:
    title: str
    target: str
    source_url: str
    read: object
    apply: object
    token: str
    blocked: str = ""
    initial: dict = field(default_factory=dict)
    part: object = None
    preparation: object = None
    destructive: bool = False
    done: str = ""


def _part_action(reader, facts, part_pk, operation):
    part = _part(reader, facts, part_pk)
    source_url = reverse(PART, args=[facts.pk, part_pk])
    target = f"Part {part.designator}"
    subject = {"actor": reader, "case_id": facts.pk, "part_id": part_pk}
    if operation == "details":
        prior = part.current
        return _Action(
            PART_CORRECT if prior else PART_RECORD,
            target,
            source_url,
            partial(PartDetailsForm, correction=bool(prior)),
            partial(record_part, **subject, evidence=part.evidence),
            part.evidence,
            blocked=_part_entry_block(facts, part),
            initial={"volume": prior.volume, "adequacy": prior.adequacy} if prior else {},
            part=part,
            done="Part details corrected." if prior else "Part details recorded.",
        )
    options = preparation_options(reader, facts.pk).get(part_pk)
    if operation == "direct":
        stains = _stain_choices()
        material_token = options.direct_evidence if options else ""
        token = ""
        if material_token and stains:
            # The write checks the selected revision under lock. Also bind the options originally
            # offered, so a POST cannot substitute a newly offered choice into an older form.
            token = salted_hmac(
                "cytology.direct.stains", repr((material_token, stains)), algorithm="sha256"
            ).hexdigest()
        return _Action(
            DIRECT,
            slide_code(part.designator, None, options.first_slide) if options else target,
            source_url,
            partial(DirectForm, stains=stains),
            partial(record_direct, **subject, evidence=material_token),
            token,
            (options.slide_reason or ("" if stains else NO_STAINS)) if options else CLOSED,
            part=part,
            done="Direct preparation recorded.",
        )
    token = options.block_evidence if options else ""
    return _Action(
        CELL_BLOCK,
        block_code(part.designator, options.first_block) if options else target,
        source_url,
        CellBlockForm,
        partial(record_cell_block, **subject, evidence=token),
        token,
        options.block_reason if options else CLOSED,
        part=part,
        done="Cell block recorded.",
    )


def _screen_action(reader, facts, kind, material_pk, action):
    if action not in SCREEN_ACTIONS:
        raise Http404("No such screening action.")
    row = _preparation(reader, facts, kind, material_pk)
    part = _part(reader, facts, row.part_id)
    title, evidence, done = SCREEN_ACTIONS[action]
    token = getattr(row, evidence)
    head = row.head
    blocked = ""
    if not token:
        blocked = (
            " ".join(row.reasons)
            or "This screening action is unavailable for this account or entry."
        )
    if action == "screen" and head:
        title = SCREEN_AGAIN
    initial = {"notes": head.notes} if token and action == "correct" else {}
    return _Action(
        title,
        row.code,
        reverse(PREPARATION, args=_prep_args(facts.pk, row)),
        partial(ScreeningForm, action=action, has_prior=bool(head)),
        partial(
            record_screening,
            actor=reader,
            case_id=facts.pk,
            slide_id=row.slide_id,
            block_id=row.block_id,
            evidence=token,
            action=action,
        ),
        token,
        blocked=blocked,
        initial=initial,
        part=part,
        preparation=row,
        destructive=action == "void",
        done=done,
    )


def _matches(action, data):
    tokens = data.getlist("evidence")
    return (
        bool(action.token)
        and len(tokens) == 1
        and len(tokens[0]) == len(action.token)
        and constant_time_compare(tokens[0], action.token)
    )


def _single_values(form, data):
    return all(name in form.fields or name == "csrfmiddlewaretoken" for name in data) and all(
        len(values) == 1 for _, values in data.lists()
    )


def _add_errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _action(request, pk, state):
    try:
        return _handle_action(request, pk, state)
    except (PermissionDenied, Http404) as error:
        if request.method == "POST" and request.headers.get("X-VR-Form") == "1":
            # The scope disappeared after the dialog opened. Drop its inputs and ask the
            # server for the normal full-page permission or missing-record response.
            status = 403 if isinstance(error, PermissionDenied) else 404
            return HttpResponse(status=status, headers={"HX-Redirect": request.path})
        raise


def _handle_action(request, pk, state):
    if request.method == "GET":
        with one_reading():
            reader, facts = _read_case(request, pk, require_screener)
            action = state(reader, facts)
            form = (
                action.read(initial={"evidence": action.token, **action.initial})
                if action.token
                else None
            )
            context = _action_context(request, reader, facts, action, form, action.blocked)
        return _render(request, facts, "action", context)

    with one_reading():
        reader, facts = _read_case(request, pk, require_screener)
        action = state(reader, facts)
    error = None
    form = None
    data = request.POST
    matches = _matches(action, data)
    if matches:
        form = action.read(data)
        matches = _single_values(form, data) and not request.FILES
        if matches and form.is_valid():
            values = {
                name: value
                for name, value in form.cleaned_data.items()
                if name not in ("evidence", "reviewed")
            }
            try:
                action.apply(**values)
            except ValidationError as exc:
                error = exc
            else:
                messages.success(request, action.done)
                return redirect(action.source_url)
    # A refusal gets its own reading. A role loss may refuse even this read. A changed case or
    # roster discards the POST entirely, including an otherwise ordinary field error.
    with one_reading():
        reader, facts = _read_case(request, pk, require_screener)
        now = state(reader, facts)
        stale = not matches or not _matches(now, data) or getattr(error, "code", None) == "stale"
        if stale:
            form = None
        elif error:
            _add_errors(form, error)
        context = _action_context(request, reader, facts, now, form, STALE if stale else "")
    return _render(request, facts, "action", context, status=409 if stale else 200)


def _action_context(request, reader, facts, action, form, blocked):
    context = _context(request, reader, facts, action.title, (action.target, action.source_url))
    context.update(
        form=form,
        blocked=blocked,
        target=action.target,
        part=action.part,
        preparation=action.preparation,
        cancel_url=action.source_url,
        destructive=action.destructive,
        recorder=name_of(reader),
    )
    return context


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def part_record(request, pk, part_pk):
    return _action(request, pk, partial(_part_action, part_pk=part_pk, operation="details"))


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def direct(request, pk, part_pk):
    return _action(request, pk, partial(_part_action, part_pk=part_pk, operation="direct"))


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def cell_block(request, pk, part_pk):
    return _action(request, pk, partial(_part_action, part_pk=part_pk, operation="block"))


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def screening_action(request, pk, kind, material_pk, action):
    return _action(
        request, pk, partial(_screen_action, kind=kind, material_pk=material_pk, action=action)
    )
