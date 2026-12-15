"""Staff pages of microtomy: the Microtomy queue of blocks without slides, a case's Slides page,
and the forms that cut slides from one block, cut the first slides of every block of a case, and
make touch or smear preparations from a part. No portal page.

Every staff role reads the queue and a case's slides page, as it reads the case
(cases.selectors.readable_cases). Histotechnologists and supervisors cut (histology.permissions;
histology.microtomy checks again on the account as it holds it).

Patient information. These pages name the case by number and its blocks and slides by their
identifiers, with the case's priority and receipt; they show no patient detail. Opening a case's
slides page is noted (core.access, kind "record") like the case's other pages.

Every address names the case and the block or part within it; one of another case answers as not
found, and the service refuses it again under its locks.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from cases.closing import refuses_closed
from cases.models import Case, case_label
from cases.selectors import case_facts, part_rows, readable_cases
from cases.status import is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from cytology.gynecology import PREPARATION_CHOICES, latest_preparations
from cytology.permissions import REVIEW_ROLES, SCREEN_ROLES
from cytology.primary import primary_state
from further_work.status import FURTHER_WORK
from intraoperative.selectors import frozen_block_ids
from labels.permissions import can_print
from referrals.guards import RETURN_FIRST
from requisitions.selectors import part_statuses

from .cytology import NO_METHOD, preparation_options
from .forms import (
    NO_STAINS,
    BlockCountForm,
    BlockCounts,
    CaseCutForm,
    CutForm,
    PreparationForm,
    stain_choices,
    stain_revision_choices,
)
from .microtomy import (
    BLOCK_NOT_IN_CASE,
    MAX_SLIDE_NUMBER,
    NUMBERS_FULL,
    Cut,
    cut_slides,
    prepare_from_part,
    replacement_kind,
)
from .models import SlideKind
from .permissions import CUT_ROLES, require_cutter
from .queues import MICROTOMY_FILTERS
from .redraw import (
    REJECTED_PART,
    changed_while_saving,
    claim_given,
    clear_errors,
    full_message,
    incomplete,
    input_errors,
    numbers_moved,
    retire_drawn,
    say_stain,
    stain_now,
)
from .selectors import case_blocks, case_slides, control_links, microtomy_queue, uncut_blocks
from .staining_views import case_note

QUEUE_COLUMNS = {
    "priority": "queue_rank",
    "number": "part__case__number",
    "received": "part__case__received_at",
}


def _slides_url(pk):
    return reverse("histology:slides", kwargs={"pk": pk})


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def queue(request):
    with one_reading():
        reader = reading_account(request)
        readable_cases(reader)  # a portal or role-less account is refused here
        return list_response(
            request,
            queryset=microtomy_queue(reader),
            columns=QUEUE_COLUMNS,
            default_sort="priority",
            template="histology/microtomy_queue.html",
            title="Microtomy",
            placeholder="Case number",
            inline=("priority", "ahead", "waiting"),
            extra=menu_reading(request, reader),
            **MICROTOMY_FILTERS,
        )


def _reading(request, pk):
    """The case's facts, parts, blocks and slides, read together (one_reading)."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    slides = case_slides(reader, pk, with_orders=facts.status == FURTHER_WORK)
    return reader, facts, part_rows(reader, pk), case_blocks(reader, pk), slides


def _next(slides, *, block=None, part=None):
    """The next slide number of a block, or of a part's own preparations."""
    if block is not None:
        taken = [slide.number for slide in slides if slide.block_pk == block]
    else:
        taken = [
            slide.number for slide in slides if slide.part_pk == part and slide.block_pk is None
        ]
    return max(taken, default=0) + 1


@transaction.non_atomic_requests
@login_required
def case_slides_page(request, pk):
    with one_reading():
        reader, facts, parts, blocks, slides = _reading(request, pk)
        roles = menu_reading(request, reader)
        statuses = part_statuses(reader, pk)
        closed = is_closed(facts.status)
        methods, options, stains = {}, {}, ()
        if facts.gynecology_workflow:
            if roles["user_roles"].intersection(SCREEN_ROLES) and not closed:
                options = preparation_options(reader, pk)
                methods = {part_pk: option.direct_kind for part_pk, option in options.items()}
                if any(option.direct_evidence for option in options.values()):
                    stains = stain_revision_choices()
            else:
                _history_id, methods = latest_preparations(pk)
        method_labels = dict(PREPARATION_CHOICES)
        rows = []
        for part in parts:
            option = options.get(part.pk)
            blocked = ""
            if option:
                blocked = option.slide_reason or (NO_STAINS if not stains else "")
            rows.append(
                {
                    "part": part,
                    "status": statuses[part.pk],
                    "method": method_labels.get(methods.get(part.pk)),
                    "can_record": option is not None,
                    "slide_blocked": blocked,
                    "missing_method": blocked == NO_METHOD,
                    "preparations": [
                        slide
                        for slide in slides
                        if slide.part_pk == part.pk and slide.block_pk is None
                    ],
                    "blocks": [
                        {
                            "block": block,
                            "slides": [slide for slide in slides if slide.block_pk == block.pk],
                        }
                        for block in blocks
                        if block.part_pk == part.pk
                    ],
                }
            )
        uncut = uncut_blocks(blocks, slides)
        gynecology = primary_state(pk) if facts.gynecology_workflow and not closed else None
        context = {
            "gynecology_blockers": gynecology.blockers if gynecology else (),
            "can_review_cytology": bool(roles["user_roles"].intersection(REVIEW_ROLES)),
            "page_title": f"Slides · {facts.number}",
            "nav_item": "cases" if facts.gynecology_workflow else None,
            "list_url": reverse("histology:microtomy"),
            "case": facts,
            "rows": rows,
            "uncut": uncut,
            "frozen_blocks": frozen_block_ids(reader, pk)
            if blocks and facts.intraoperative_count
            else (),
            "cuttable": any(not block.out for block in uncut),
            "holding": any(row.holding for row in statuses.values()),
            "has_rejection": any(row.rejected for row in statuses.values()),
            # A closed case takes no work (cases.services): its page offers none.
            "closed": closed,
            "can_print_labels": can_print(reader) and not closed,
            "can_cut": bool(roles["user_roles"].intersection(CUT_ROLES)) and not closed,
            **control_links(reader, (slide.control for slide in slides)),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "histology/case_slides.html", context)


def _numbers_note(code):
    return (
        f"The slides are numbered from {code} on. If someone records slides here before you "
        "save, nothing is saved and the page shows the new numbers."
    )


def _crumbs(facts, current):
    return [
        ("Microtomy", reverse("histology:microtomy")),
        (facts.number, _slides_url(facts.pk)),
        (current, None),
    ]


def _room(slides, first, *, block=None, part=None):
    """How many more slides a block (or a part's own preparations) can take from `first`: the
    numbers up to the most a block or part has, less those kept for its slides waiting to be cut
    again (histology.microtomy.waiting); and how many are kept."""
    if block is not None:
        kept = sum(1 for slide in slides if slide.block_pk == block and slide.awaiting_cut_again)
    else:
        kept = sum(
            1
            for slide in slides
            if slide.part_pk == part and slide.block_pk is None and slide.awaiting_cut_again
        )
    return MAX_SLIDE_NUMBER - kept - first + 1, kept


def _no_room(where, kept, first, unavailable=0):
    """Why a block or part takes no further ordinary slide: it has the most slides a block or part
    can have (`first` beyond the last number), or its numbers left are kept for its rejected slides
    waiting to be cut again, of which `unavailable` need a stain the catalog does not offer now."""
    if first > MAX_SLIDE_NUMBER:
        message = full_message(where)
        if kept:
            message += (
                f" Its {kept} rejected slide{'s' * (kept != 1)} waiting to be cut again cannot "
                "be cut again from it."
            )
        return message
    left = MAX_SLIDE_NUMBER - first + 1
    if left < kept:
        message = (
            f"{where} has {left} slide number{'s' * (left != 1)} left and {kept} rejected slides "
            f"waiting to be cut again: only {left} of them can be cut again from it"
        )
        message += "."
        if unavailable:
            now = min(left, kept - unavailable)
            message += (
                f" Of them, {unavailable} need{'s' * (unavailable == 1)} a stain the catalog does "
                f"not offer now, so {now} can be cut again now."
            )
        return message
    kept_text = (
        f"{where} has no slide number left but those kept for its {kept} rejected "
        f"slide{'s' * (kept != 1)} waiting to be cut again"
    )
    possible = kept - unavailable
    if not unavailable:
        return f"{kept_text}: cut {'them' if kept != 1 else 'it'} again from Staining and checking."
    if not possible:
        return f"{kept_text}: none can be cut again now, as the stain catalog offers no stain."
    return (
        f"{kept_text}: {possible} can be cut again now from Staining and checking; the others "
        "need a stain the catalog does not offer now."
    )


def _needing_stain(slides, stain_offered, *, block=None, part=None):
    """How many of a block's (or a part's own) rejected slides waiting to be cut again cannot be
    cut again now: their replacement takes a stain and the catalog offers none."""
    if stain_offered:
        return 0
    if block is not None:
        waiting = [slide for slide in slides if slide.block_pk == block]
    else:
        waiting = [slide for slide in slides if slide.part_pk == part and slide.block_pk is None]
    return sum(
        1
        for slide in waiting
        if slide.awaiting_cut_again
        and not slide.order
        and replacement_kind(slide.kind, block is not None) != SlideKind.UNSTAINED
    )


def _retire(form, stain_said, message):
    """A microtomy form drawn retired: the entries kept, nothing left to correct on it, why said
    (and the stain chosen, when the catalog no longer offers it)."""
    clear_errors(form)
    if stain_said is not None:
        form.add_error(None, stain_said)
    form.add_error(None, message)


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def cut_block(request, pk, block_pk):
    """Cut slides from one block. The numbers and the stain options the form shows come from one
    reading. A form posted and not saved is drawn again from one reading taken after the attempt
    (histology.redraw). A block withdrawn, before the save or during it, or one with no slide
    number left, draws the form retired: the entries as typed, why said, and no number to write
    on a slide."""
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        if facts.gynecology_workflow:
            raise Http404("No such microtomy work.")
        require_cutter(reader)
        block = next((row for row in blocks if row.pk == block_pk), None)
        if block is None:
            raise Http404("No such block in this case.")
        first = _next(slides, block=block.pk)
        room, kept = _room(slides, first, block=block.pk)
        stain_offered = bool(stain_choices())
        form = CutForm(initial={"first": first})
        if block.part_rejected and request.method == "GET":
            form = retire_drawn(form, REJECTED_PART)
        elif room < 1 and request.method == "GET":
            unavailable = _needing_stain(slides, stain_offered, block=block.pk)
            form = retire_drawn(form, _no_room(f"Block {block.code}", kept, first, unavailable))
    if block.withdrawn and request.method == "GET":
        note = case_note(facts)
        messages.info(request, f"Block {block.code} was withdrawn. No slide is cut from it. {note}")
        return redirect(_slides_url(pk))
    if request.method == "POST":
        refused = None
        if not block.part_rejected and not block.withdrawn and not block.out and room >= 1:
            posted = CutForm(request.POST)
            if posted.is_valid():
                try:
                    made = cut_slides(
                        actor=request.user,
                        case_id=pk,
                        cuts=[
                            Cut(
                                block.pk,
                                posted.cleaned_data["first"],
                                posted.cleaned_data["count"],
                            )
                        ],
                        kind=posted.cleaned_data["kind"],
                        **posted.stain_arguments(),
                    )
                except ValidationError as exc:
                    refused = exc
                else:
                    codes = ", ".join(f"{block.code}-{slide.number}" for slide in made)
                    messages.success(
                        request,
                        f"Slides cut from block {block.code}: {codes}. {case_note(facts)}",
                    )
                    return redirect(_slides_url(pk))
        with one_reading():
            reader, facts, _parts, blocks, slides = _reading(request, pk)
            require_cutter(reader)
            block = next(row for row in blocks if row.pk == block_pk)
            first = _next(slides, block=block.pk)
            room, kept = _room(slides, first, block=block.pk)
            stain_offered = bool(stain_choices())
            retired = block.part_rejected or block.withdrawn or block.out or room < 1
            data = request.POST.copy()
            data["first"] = "" if retired else str(first)
            data, stain_said = stain_now(data, retired=retired)
            form = CutForm(data)
            form.is_valid()
        form.errors.pop("first", None)  # the page's claim, not an entry
        if block.part_rejected:
            _retire(form, stain_said, REJECTED_PART)
        elif block.withdrawn:
            by = block.withdrawn_by
            withdrawn = f"Block {block.code} was withdrawn by {by}: no slide is cut from it."
            _retire(form, stain_said, withdrawn)
        elif block.out:
            _retire(form, stain_said, RETURN_FIRST)
        elif room < 1:
            unavailable = _needing_stain(slides, stain_offered, block=block.pk)
            _retire(form, stain_said, _no_room(f"Block {block.code}", kept, first, unavailable))
        else:
            state = refused is not None and input_errors(form, refused)
            posted_first = request.POST.get("first")
            _said(form, state, stain_said, posted_first, first, block.code, room=room, kept=kept)
    retired = block.part_rejected or block.withdrawn or block.out or room < 1
    title = f"Cut slides from block {block.code}"
    # Rejected slides of this block waiting to be cut again: Cut again records the new slide in
    # place of each (histology.microtomy.cut_again), which this form does not. A cut again is
    # offered only when it can be recorded now: the block has a number left and, for a stained
    # slide, the catalog offers a stain or an order already fixes its revision.
    awaiting = []
    for slide in slides:
        if slide.block_pk == block.pk and slide.awaiting_cut_again:
            why = None
            if block.out:
                why = "the block is out on a send-out"
            elif first > MAX_SLIDE_NUMBER:
                why = "the block has no slide number left"
            elif not stain_offered and not slide.unstained and not slide.order:
                why = "the stain catalog offers no stain"
            awaiting.append({"pk": slide.pk, "code": slide.code, "why": why})
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/cut_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": block,
            "awaiting": awaiting,
            "note": None if retired else _numbers_note(f"{block.code}-{first}"),
            "form": form,
            "retired": retired,
            "part_rejected": block.part_rejected,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )


def _said(form, state, stain_said, posted_first, first, where, *, room, kept, label=None):
    """What a block's or a part's form drawn again says (histology.redraw): the stain as the
    catalog holds it, a count beyond the numbers left in this reading, an incomplete claim, the
    next number moved, or that the records changed while the save was made."""
    say_stain(form, stain_said)
    # The count as typed, read without the field's own limits: a count over both the per-save
    # maximum and the numbers left gets the smaller allowance too.
    try:
        count = CutForm.base_fields["count"].to_python(form.data.get("count"))
    except ValidationError:
        count = None
    over = count is not None and count > room
    # What one save can take: the numbers left, and at most the count field's own maximum.
    allowed = min(room, CutForm.base_fields["count"].max_value)
    if over and kept:
        form.add_error(
            "count",
            f"A block or part has at most {MAX_SLIDE_NUMBER} slides, and the last {kept} of the "
            f"numbers left are kept for slides waiting to be cut again: {room} more can be cut "
            f"here, at most {allowed} in one save.",
        )
    elif over:
        form.add_error(
            "count",
            f"{NUMBERS_FULL} {room} more can be cut here: cut at most {allowed} in one save.",
        )
    if not claim_given(CutForm.base_fields["first"], posted_first):
        form.add_error(None, incomplete("the form"))
    elif posted_first != str(first):
        form.add_error(None, numbers_moved(label or f"block {where}", where, first, posted_first))
    elif state and stain_said is None and not over:
        form.add_error(None, changed_while_saving("the slides or the stain catalog"))


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def prepare_part(request, pk, part_pk):
    """Make touch or smear preparations from a part. The numbers and the stain options the form
    shows come from one reading; a form posted and not saved is drawn again from one reading taken
    after the attempt (histology.redraw). A part with no slide number left draws the form
    retired."""
    with one_reading():
        reader, facts, parts, _blocks, slides = _reading(request, pk)
        if facts.gynecology_workflow:
            raise Http404("No such microtomy work.")
        require_cutter(reader)
        part = next((row for row in parts if row.pk == part_pk), None)
        if part is None or part.containers is None:
            raise Http404("No such part in this case.")
        rejected = part_statuses(reader, pk)[part.pk].rejected
        first = _next(slides, part=part.pk)
        room, kept = _room(slides, first, part=part.pk)
        form = PreparationForm(initial={"first": first})
        if rejected and request.method == "GET":
            form = retire_drawn(form, REJECTED_PART)
        elif room < 1 and request.method == "GET":
            unavailable = _needing_stain(slides, bool(stain_choices()), part=part.pk)
            where = f"Part {part.designator}"
            form = retire_drawn(form, _no_room(where, kept, first, unavailable))
    where = part.designator
    if request.method == "POST":
        posted = PreparationForm(request.POST)
        refused = None
        if not rejected and room >= 1 and posted.is_valid():
            try:
                made = prepare_from_part(
                    actor=request.user,
                    case_id=pk,
                    part_id=part.pk,
                    first=posted.cleaned_data["first"],
                    count=posted.cleaned_data["count"],
                    kind=posted.cleaned_data["kind"],
                    **posted.stain_arguments(),
                )
            except ValidationError as exc:
                refused = exc
            else:
                codes = ", ".join(f"{where}-{slide.number}" for slide in made)
                messages.success(
                    request, f"Preparations of part {where}: {codes}. {case_note(facts)}"
                )
                return redirect(_slides_url(pk))
        with one_reading():
            reader, facts, _parts, _blocks, slides = _reading(request, pk)
            require_cutter(reader)
            rejected = part_statuses(reader, pk)[part.pk].rejected
            first = _next(slides, part=part.pk)
            room, kept = _room(slides, first, part=part.pk)
            stain_offered = bool(stain_choices())
            data = request.POST.copy()
            retired = rejected or room < 1
            data["first"] = "" if retired else str(first)
            data, stain_said = stain_now(data, retired=retired)
            form = PreparationForm(data)
            form.is_valid()
        form.errors.pop("first", None)  # the page's claim, not an entry
        if rejected:
            _retire(form, stain_said, REJECTED_PART)
        elif room < 1:
            unavailable = _needing_stain(slides, stain_offered, part=part.pk)
            _retire(form, stain_said, _no_room(f"Part {where}", kept, first, unavailable))
        else:
            state = refused is not None and input_errors(form, refused)
            posted_first = request.POST.get("first")
            _said(
                form,
                state,
                stain_said,
                posted_first,
                first,
                where,
                room=room,
                kept=kept,
                label=f"part {where}",
            )
    retired = rejected or room < 1
    title = f"Make preparations from part {where}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/cut_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": part,
            "note": None if retired else _numbers_note(f"{where}-{first}"),
            "form": form,
            "retired": retired,
            "part_rejected": rejected,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record preparations",
        },
    )


# The most rows the whole-case form lists (histology.forms.BlockCounts); a case with more blocks
# without slides has the rest cut on a second visit.
MAX_ROWS = 500
NO_BLOCK_WAITING = (
    "No block of this case is waiting for its first slides: each has slides or was withdrawn."
)
CASE_NOTE = (
    "Each block's slides are numbered from 1. A block that someone cuts before you save makes the "
    "whole save refused."
)


def _case_note(uncut):
    if len(uncut) <= MAX_ROWS:
        return CASE_NOTE
    return (
        f"{CASE_NOTE} This case has {len(uncut)} blocks without slides: the form lists "
        f"{MAX_ROWS} of them. Record these, then open the form again for the rest."
    )


ROW_FIELDS = ("block", "first", "count")


def _row_field(key):
    """A whole-case row field's index text and name, from `cut-<index>-<name>`, the index being
    any text (a damaged post may carry any); None for another key. Plain string tests, so a long
    posted key costs time in proportion to its length."""
    if not key.startswith("cut-"):
        return None
    for name in ROW_FIELDS:
        suffix = f"-{name}"
        if key.endswith(suffix) and len(key) >= len("cut-") + len(suffix):
            return key[len("cut-") : -len(suffix)], name
    return None


def _canonical(index):
    """Whether a row index is written as the page writes it: 0, 1, 2, ... (at most MAX_ROWS rows,
    so at most four digits, without a leading zero)."""
    return (
        index.isascii()
        and index.isdigit()
        and len(index) <= 4
        and (index == "0" or not index.startswith("0"))
    )


MANAGEMENT = ("TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS")


def _typed_rows(posted):
    """The posted whole-case rows, found by their fields, not by the form's row count. Returns
    the count typed on each block whose row is plain (one block, one first number of 1 and one
    count, under an index written as the page writes it, the block named by no other row), by
    block id, as typed; every other row, as the values it carried, for the page to give back as
    text, since its count cannot be put on a block without guessing; and whether the form came
    incomplete or inconsistent (any such row, row counts that do not match the rows sent, or a
    management field sent twice or not a whole number). Such a form is never saved."""
    rows, incomplete_rows, named = {}, False, {}
    for key in posted:
        if key.startswith("cut-") and key[4:] not in MANAGEMENT:
            if key.endswith("-block"):
                # Every block a row field names, however the row is written, is contested by it.
                for value in posted.getlist(key):
                    block = whole_number(value)
                    if block is not None:
                        named[block] = named.get(block, 0) + 1
            found = _row_field(key)
            if found is None:
                incomplete_rows = True
                continue
            index, name = found
            rows.setdefault(index, {})[name] = posted.getlist(key)
    canonical = sorted(int(index) for index in rows if _canonical(index))
    total = posted.get("cut-TOTAL_FORMS")
    incomplete_rows = incomplete_rows or (
        len(canonical) != len(rows)
        or total != str(len(rows))
        or posted.get("cut-INITIAL_FORMS") != total
        or canonical != list(range(len(canonical)))
        or any(
            len(posted.getlist(f"cut-{name}")) > 1
            or (
                posted.get(f"cut-{name}") not in (None, "")
                and whole_number(posted.get(f"cut-{name}")) is None
            )
            for name in MANAGEMENT
        )
    )
    typed, carried = {}, []
    for index in sorted(rows, key=lambda raw: (whole_number(raw, max_digits=19) or 0, raw)):
        fields = rows[index]
        blocks = fields.get("block", [])
        block = whole_number(blocks[0]) if len(blocks) == 1 else None
        plain = (
            _canonical(index)
            and block is not None
            and named.get(block) == 1
            and fields.get("first") == ["1"]
            and len(fields.get("count", [])) == 1
        )
        if plain:
            typed[block] = fields["count"][0]
        else:
            incomplete_rows = True
            carried.append(([whole_number(value) for value in blocks], fields.get("count", [])))
    return typed, carried, set(named), incomplete_rows


def _carried_text(blocks, counts, codes):
    """A row that was not kept, in words: the blocks it named and the counts it carried (a block
    no longer waiting for its first slides is named in the page's message of blocks left out)."""

    def name(pk_):
        if pk_ is None:
            return "no block"
        return codes.get(pk_, "a block not in this case")

    named = [name(pk_) for pk_ in blocks] or ["no block"]
    given = [count if count != "" else "blank" for count in counts] or ["no count"]
    return f"{', '.join(named)} ({', '.join(given)})"


def _rank(value):
    """The order rows are kept in when the form cannot list them all: a count of slides first,
    then an entry to correct, then a block left for later."""
    if _is_zero(value):
        return 2
    try:
        count = BlockCountForm.base_fields["count"].clean(value)
    except ValidationError:
        return 1
    return 0 if count is not None and count > 0 else 1


def _is_zero(value):
    """Whether a typed count leaves its block for later, read as the form's count field reads
    it: anything else (a count of slides, or an entry to correct) is kept before such rows."""
    try:
        return BlockCountForm.base_fields["count"].to_python(value) == 0
    except ValidationError:
        return False


def _case_redraw(request, pk, refused):
    """The whole-case form posted and not saved, drawn again from one reading taken after the
    attempt (histology.redraw). Its rows are the blocks without slides in that reading, at most
    MAX_ROWS: first those the posted form listed, with the counts typed (a count given before one
    left at 0), then blocks it did not list (added meanwhile) with no slide to cut until a count is
    given. A block cut or withdrawn meanwhile is left out and named, and so is a block with a count
    the form had no room for, with its count; a row naming a block of another case, or an
    incomplete row, is refused. With no block left, the form is retired. Returns the case's facts,
    the forms, the block codes and the blocks without slides, all from that reading."""
    typed, carried, mentioned, incomplete_rows = _typed_rows(request.POST)
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        require_cutter(reader)
        waiting = uncut_blocks(blocks, slides)
        uncut = [block for block in waiting if not block.out]
        out = [block.code for block in waiting if block.out]
        codes = {block.pk: block.code for block in blocks}
        open_ids = {block.pk for block in uncut}
        listed = [block for block in uncut if block.pk in typed]
        listed.sort(key=lambda block: _rank(typed[block.pk]))
        kept, deferred = listed[:MAX_ROWS], listed[MAX_ROWS:]
        room = MAX_ROWS - len(kept)
        # Blocks the posted form named on a row not kept come before blocks it did not name
        # (added meanwhile), so a count given back as text can be given again on its row.
        unlisted = sorted(
            (block for block in uncut if block.pk not in typed),
            key=lambda block: block.pk not in mentioned,
        )[:room]
        added = [block for block in unlisted if block.pk not in mentioned]
        chosen = {block.pk for block in [*kept, *unlisted]}
        offered = [block for block in uncut if block.pk in chosen]
        rejected = {block.pk for block in blocks if block.part_rejected}
        away = {block.pk for block in blocks if block.out}
        rejected_codes = sorted(codes[pk_] for pk_ in {*typed, *mentioned} & rejected)
        gone = sorted(
            codes[pk_]
            for pk_ in {*typed, *mentioned}
            if pk_ in codes and pk_ not in open_ids and pk_ not in rejected and pk_ not in away
        )
        foreign = any(pk_ not in codes for pk_ in typed)
        data = request.POST.copy()
        for key in [key for key in data if key.startswith("cut-")]:
            del data[key]
        data["cut-TOTAL_FORMS"] = str(len(offered))
        data["cut-INITIAL_FORMS"] = str(len(offered))
        data["cut-MIN_NUM_FORMS"] = "0"
        data["cut-MAX_NUM_FORMS"] = str(MAX_ROWS)
        for index, block in enumerate(offered):
            data[f"cut-{index}-block"] = str(block.pk)
            data[f"cut-{index}-first"] = "1"
            count = typed.get(block.pk, "0")
            data[f"cut-{index}-count"] = "" if count is None else count
        data, stain_said = stain_now(data, retired=not offered)
        form = CaseCutForm(data)
        form.is_valid()
        counts = BlockCounts(data, prefix="cut")
        counts.is_valid()
    if not offered:
        clear_errors(form)  # nothing is left to correct on a retired form
        state = False
        if stain_said is not None:
            form.add_error(None, stain_said)
    else:
        state = refused is not None and input_errors(form, refused)
        say_stain(form, stain_said)
    if foreign:
        form.add_error(None, BLOCK_NOT_IN_CASE)
    if rejected_codes:
        form.add_error(
            None,
            f"Left out because their specimen parts were rejected: {', '.join(rejected_codes)}.",
        )
    if gone:
        form.add_error(
            None,
            f"Left out, as slides were cut from them or they were withdrawn meanwhile: "
            f"{', '.join(gone)}.",
        )
    left = [
        f"{block.code} ({typed[block.pk]})" for block in deferred if not _is_zero(typed[block.pk])
    ]
    if left:
        form.add_error(
            None,
            f"Left out, as the form lists at most {MAX_ROWS} blocks, with what you typed: "
            f"{', '.join(left)}. Cut them from each block's Cut slides page (from the Slides "
            "page), or record this form and open it again.",
        )
    if added and (typed or mentioned or carried):
        form.add_error(
            None,
            f"Not named by the form you saved, now listed with no slide to cut until you give a "
            f"count: {', '.join(block.code for block in added)}.",
        )
    if carried:
        given = "; ".join(_carried_text(blocks_, counts_, codes) for blocks_, counts_ in carried)
        offered_ids = {block.pk for block in offered}
        # A row whose every count is 0 left its block for later: no instruction to cut it.
        named_open = sorted(
            {
                pk_
                for blocks_, counts_ in carried
                if not counts_ or not all(_is_zero(count) for count in counts_)
                for pk_ in blocks_
                if pk_ in open_ids
            },
            key=lambda pk_: codes[pk_],
        )
        listed_here = [codes[pk_] for pk_ in named_open if pk_ in offered_ids]
        elsewhere = [codes[pk_] for pk_ in named_open if pk_ not in offered_ids]
        steps = []
        if listed_here:
            steps.append(f"Give their counts again on {', '.join(listed_here)} below.")
        if elsewhere:
            steps.append(f"Cut {', '.join(elsewhere)} from each block's own Cut slides page.")
        # Blocks named only on rows left at 0 keep that choice: they stay for later.
        zero_open = sorted(
            {
                codes[pk_]
                for blocks_, counts_ in carried
                if counts_ and all(_is_zero(count) for count in counts_)
                for pk_ in blocks_
                if pk_ in open_ids
            }
            - set(listed_here)
            - set(elsewhere)
        )
        if zero_open:
            steps.append(f"{', '.join(zero_open)} stay at 0, left for later as you typed.")
        named_gone = any(
            pk_ in codes and pk_ not in open_ids for blocks_, _counts in carried for pk_ in blocks_
        )
        if not offered:
            steps.append("No block is left to cut them from.")
        elif not steps and named_gone:
            steps.append("None of the blocks they name is waiting for its first slides now.")
        then = " ".join(steps)
        form.add_error(
            None,
            f"Not kept, as these rows did not name one block each, plainly: {given}. "
            f"{then}".strip(),
        )
    if not offered and not out:
        message = (
            "No block from a remaining part is waiting for its first slides."
            if rejected
            else NO_BLOCK_WAITING
        )
        form.add_error(None, message)
    elif incomplete_rows:
        form.add_error(None, incomplete("the rows"))
    elif state and not (
        foreign
        or gone
        or rejected_codes
        or left
        or added
        or stain_said
        or (out and getattr(refused, "code", None) == "out")
    ):
        form.add_error(None, changed_while_saving("the case's blocks or the stain catalog"))
    if offered:
        for error in counts.non_form_errors():
            form.add_error(None, error)
    return facts, form, counts, codes, uncut, out


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def cut_case(request, pk):
    """Cut the first slides of every block of a case without slides. The blocks the form lists
    and its stain options come from one reading, at most MAX_ROWS blocks at a time. A form posted
    and not saved is drawn again from one reading taken after the attempt (_case_redraw)."""
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        if facts.gynecology_workflow:
            raise Http404("No such microtomy work.")
        require_cutter(reader)
        waiting = uncut_blocks(blocks, slides)
        uncut = [block for block in waiting if not block.out]
        out = [block.code for block in waiting if block.out]
        initial = [{"block": block.pk, "first": 1, "count": 1} for block in uncut[:MAX_ROWS]]
        form = CaseCutForm()
        counts = BlockCounts(initial=initial, prefix="cut")
    if not waiting and request.method == "GET":
        reason = (
            "No block from a remaining part is waiting for its first slides."
            if any(block.part_rejected for block in blocks)
            else NO_BLOCK_WAITING
        )
        messages.info(request, f"{reason} {case_note(facts)}")
        return redirect(_slides_url(pk))
    codes = {block.pk: block.code for block in blocks}
    if request.method == "POST":
        posted = CaseCutForm(request.POST)
        posted_counts = BlockCounts(request.POST, prefix="cut")
        refused = None
        _typed, _carried, _mentioned, incomplete_rows = _typed_rows(request.POST)
        if (posted.is_valid() & posted_counts.is_valid()) and not incomplete_rows:
            rows = [row for row in posted_counts.cleaned_data if row]
            try:
                made = cut_slides(
                    actor=request.user,
                    case_id=pk,
                    cuts=[Cut(row["block"], row["first"], row["count"]) for row in rows],
                    kind=posted.cleaned_data["kind"],
                    **posted.stain_arguments(),
                )
            except ValidationError as exc:
                refused = exc
            else:
                count = len(made)
                label = case_label(facts.number, facts.is_demonstration)
                messages.success(request, f"{count} slide{'s' * (count != 1)} cut for {label}.")
                return redirect(_slides_url(pk))
        facts, form, counts, codes, uncut, out = _case_redraw(request, pk, refused)
    # Each row named by its block.
    for row in counts.forms:
        value = row["block"].value()
        try:
            row.code = codes[int(value)]
        except KeyError, TypeError, ValueError:
            row.code = ""
    title = f"Cut the first slides of {facts.number}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/cut_case_form.html",
        {
            "page_title": title,
            "case": facts,
            "form": form,
            "counts": counts,
            "note": _case_note(uncut) if uncut else "",
            "out": out,
            "retired": not uncut,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )
