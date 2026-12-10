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

from cases.models import Case, case_label
from cases.selectors import case_facts, part_rows, readable_cases
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind

from .forms import (
    BlockCounts,
    CaseCutForm,
    CutForm,
    MicrotomyFilter,
    PreparationForm,
)
from .microtomy import BLOCK_NOT_IN_CASE, Cut, cut_slides, prepare_from_part
from .permissions import CUT_ROLES, require_cutter
from .redraw import (
    changed_while_saving,
    fresh_stain,
    input_errors,
    numbers_moved,
    say_stain_changed,
)
from .selectors import case_blocks, case_slides, microtomy_queue
from .staining_views import case_note

QUEUE_COLUMNS = {
    "priority": "queue_rank",
    "number": "part__case__number",
    "received": "part__case__received_at",
}


def _slides_url(pk):
    return reverse("histology:slides", kwargs={"pk": pk})


def _refine(queryset, cleaned):
    text = (cleaned.get("q") or "").strip()
    if text:
        queryset = queryset.filter(part__case__number__icontains=text)
    return queryset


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
            form_class=MicrotomyFilter,
            search_fields=(),  # in _refine: the case number
            filter_fields={"priority": "part__case__priority"},
            template="histology/microtomy_queue.html",
            title="Microtomy",
            placeholder="Case number",
            inline=("priority",),
            extra=menu_reading(request, reader),
            refine=_refine,
        )


def _reading(request, pk):
    """The case's facts, parts, blocks and slides, read together (one_reading)."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    return reader, facts, part_rows(reader, pk), case_blocks(reader, pk), case_slides(reader, pk)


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
        rows = []
        for part in parts:
            rows.append(
                {
                    "part": part,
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
        uncut = [
            block
            for block in blocks
            if not block.withdrawn and not any(slide.block_pk == block.pk for slide in slides)
        ]
        context = {
            "page_title": f"Slides · {facts.number}",
            "list_url": reverse("histology:microtomy"),
            "case": facts,
            "rows": rows,
            "uncut": uncut,
            "can_cut": bool(roles["user_roles"].intersection(CUT_ROLES)),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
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


@require_http_methods(["GET", "POST"])
@login_required
def cut_block(request, pk, block_pk):
    """Cut slides from one block. The numbers and the stain options the form shows come from one
    reading. A form posted and not saved is drawn again from one reading taken after the attempt
    (histology.redraw); a block withdrawn, before the save or during it, draws the form retired:
    the entries as typed, the withdrawal said, and no number to write on a slide."""
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        require_cutter(reader)
        block = next((row for row in blocks if row.pk == block_pk), None)
        if block is None:
            raise Http404("No such block in this case.")
        first = _next(slides, block=block.pk)
        form = CutForm(initial={"first": first})
    if block.withdrawn and request.method == "GET":
        note = case_note(facts)
        messages.info(request, f"Block {block.code} was withdrawn. No slide is cut from it. {note}")
        return redirect(_slides_url(pk))
    if request.method == "POST":
        refused = None
        if not block.withdrawn:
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
        changed = None
        with one_reading():
            _reader, facts, _parts, blocks, slides = _reading(request, pk)
            block = next(row for row in blocks if row.pk == block_pk)
            first = _next(slides, block=block.pk)
            data = request.POST
            if not block.withdrawn:
                data = data.copy()
                data["first"] = str(first)
                data, changed = fresh_stain(data)
            form = CutForm(data)
            form.is_valid()
        if block.withdrawn:
            if refused is not None:
                input_errors(form, refused, skip=("stain",))
            form.add_error(
                None,
                f"Block {block.code} was withdrawn by {block.withdrawn_by}: no slide is cut from "
                "it.",
            )
        else:
            _said(form, refused, changed, request.POST.get("first"), first, block.code)
    title = f"Cut slides from block {block.code}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(
        request,
        "histology/cut_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": block,
            # Rejected slides of this block waiting to be cut again: Cut again records the new
            # slide in place of each (histology.microtomy.cut_again), which this form does not.
            "awaiting": [
                slide for slide in slides if slide.block_pk == block.pk and slide.awaiting_cut_again
            ],
            "note": None if block.withdrawn else _numbers_note(f"{block.code}-{first}"),
            "form": form,
            "retired": block.withdrawn,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )


def _said(form, refused, changed, posted_first, first, where, *, label=None):
    """What a block's or a part's form drawn again says (histology.redraw): the refusal's errors
    about the entries, a stain changed meanwhile, the next number moved, or that the records
    changed while the save was made."""
    skip = ("stain",) if changed is not None else ()
    state = refused is not None and input_errors(form, refused, skip=skip)
    say_stain_changed(form, changed)
    if posted_first != str(first):
        form.add_error(None, numbers_moved(label or f"block {where}", where, first, posted_first))
    elif state and changed is None:
        form.add_error(None, changed_while_saving("the case's slides", "them"))


@require_http_methods(["GET", "POST"])
@login_required
def prepare_part(request, pk, part_pk):
    """Make touch or smear preparations from a part. The numbers and the stain options the form
    shows come from one reading; a form posted and not saved is drawn again from one reading taken
    after the attempt (histology.redraw)."""
    with one_reading():
        reader, facts, parts, _blocks, slides = _reading(request, pk)
        require_cutter(reader)
        part = next((row for row in parts if row.pk == part_pk), None)
        if part is None:
            raise Http404("No such part in this case.")
        first = _next(slides, part=part.pk)
        form = PreparationForm(initial={"first": first})
    if request.method == "POST":
        posted = PreparationForm(request.POST)
        refused = None
        if posted.is_valid():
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
                codes = ", ".join(f"{part.designator}-{slide.number}" for slide in made)
                messages.success(
                    request,
                    f"Preparations of part {part.designator}: {codes}. {case_note(facts)}",
                )
                return redirect(_slides_url(pk))
        with one_reading():
            _reader, facts, _parts, _blocks, slides = _reading(request, pk)
            first = _next(slides, part=part.pk)
            data = request.POST.copy()
            data["first"] = str(first)
            data, changed = fresh_stain(data)
            form = PreparationForm(data)
            form.is_valid()
        where = part.designator
        _said(
            form, refused, changed, request.POST.get("first"), first, where, label=f"part {where}"
        )
    title = f"Make preparations from part {part.designator}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(
        request,
        "histology/cut_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": part,
            "note": _numbers_note(f"{part.designator}-{first}"),
            "form": form,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record preparations",
        },
    )


# The most rows the whole-case form lists (histology.forms.BlockCounts); a case with more blocks
# without slides has the rest cut on a second visit.
MAX_ROWS = 500
CASE_NOTE = (
    "Each block's slides are numbered from 1. A block that someone cuts before you save makes the "
    "whole save refused."
)


def _case_note(uncut):
    if len(uncut) <= MAX_ROWS:
        return CASE_NOTE
    return (
        f"{CASE_NOTE} This case has {len(uncut)} blocks without slides: the form lists the first "
        f"{MAX_ROWS}. Record these, then open the form again for the rest."
    )


def _uncut(blocks, slides):
    cut = {slide.block_pk for slide in slides}
    return [block for block in blocks if not block.withdrawn and block.pk not in cut]


def _typed_counts(posted):
    """The count typed for each block of the posted whole-case form, by block id, as typed."""
    typed = {}
    total = whole_number(posted.get("cut-TOTAL_FORMS"), max_digits=4) or 0
    for index in range(total):
        block = whole_number(posted.get(f"cut-{index}-block"))
        if block is not None and block not in typed:
            typed[block] = posted.get(f"cut-{index}-count")
    return typed


def _case_redraw(request, pk, refused):
    """The whole-case form posted and not saved, drawn again from one reading taken after the
    attempt (histology.redraw): a row for each block without slides in that reading, with the
    count typed for it; a block cut or withdrawn meanwhile left out and named; a block the posted
    form did not list (added meanwhile) listed and named, with no slide to cut until a count is
    given; a row naming a block of another case refused; with no block left, the form is
    retired. Returns the case's facts, the forms, the block codes and the blocks
    without slides, all from that reading."""
    typed = _typed_counts(request.POST)
    with one_reading():
        _reader, facts, _parts, blocks, slides = _reading(request, pk)
        uncut = _uncut(blocks, slides)
        offered = uncut[:MAX_ROWS]
        codes = {block.pk: block.code for block in blocks}
        open_ids = {block.pk for block in uncut}
        gone = sorted(codes[pk_] for pk_ in typed if pk_ in codes and pk_ not in open_ids)
        foreign = any(pk_ not in codes for pk_ in typed)
        added = [block.code for block in offered if block.pk not in typed]
        data = request.POST.copy()
        for key in [key for key in data if key.startswith("cut-")]:
            del data[key]
        data["cut-TOTAL_FORMS"] = str(len(offered))
        data["cut-INITIAL_FORMS"] = str(len(offered))
        for index, block in enumerate(offered):
            data[f"cut-{index}-block"] = str(block.pk)
            data[f"cut-{index}-first"] = "1"
            count = typed.get(block.pk, "0")
            data[f"cut-{index}-count"] = "" if count is None else count
        data, changed = fresh_stain(data)
        form = CaseCutForm(data)
        form.is_valid()
        counts = BlockCounts(data, prefix="cut")
        counts.is_valid()
    skip = ("stain",) if changed is not None else ()
    state = refused is not None and input_errors(form, refused, skip=skip)
    say_stain_changed(form, changed)
    if foreign:
        form.add_error(None, BLOCK_NOT_IN_CASE)
    if gone:
        form.add_error(
            None,
            f"Left out, as slides were cut from them or they were withdrawn meanwhile: "
            f"{', '.join(gone)}. The other rows are kept as you typed them.",
        )
    if added:
        form.add_error(
            None,
            f"Not on the form you saved, now listed with no slide to cut until you give a "
            f"count: {', '.join(added)}.",
        )
    if not offered:
        form.add_error(
            None, "Every block of this case has slides now: nothing is left to cut here."
        )
    elif state and not (foreign or gone or added or changed):
        form.add_error(None, changed_while_saving("the case's blocks", "them"))
    for error in counts.non_form_errors():
        form.add_error(None, error)
    return facts, form, counts, codes, uncut


@require_http_methods(["GET", "POST"])
@login_required
def cut_case(request, pk):
    """Cut the first slides of every block of a case without slides. The blocks the form lists
    and its stain options come from one reading, at most MAX_ROWS blocks at a time. A form posted
    and not saved is drawn again from one reading taken after the attempt (_case_redraw)."""
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        require_cutter(reader)
        uncut = _uncut(blocks, slides)
        initial = [{"block": block.pk, "first": 1, "count": 1} for block in uncut[:MAX_ROWS]]
        form = CaseCutForm()
        counts = BlockCounts(initial=initial, prefix="cut")
    if not uncut and request.method == "GET":
        messages.info(request, f"Every block of this case has slides. {case_note(facts)}")
        return redirect(_slides_url(pk))
    codes = {block.pk: block.code for block in blocks}
    if request.method == "POST":
        posted = CaseCutForm(request.POST)
        posted_counts = BlockCounts(request.POST, prefix="cut")
        refused = None
        if posted.is_valid() & posted_counts.is_valid():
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
        facts, form, counts, codes, uncut = _case_redraw(request, pk, refused)
    # Each row named by its block.
    for row in counts.forms:
        value = row["block"].value()
        try:
            row.code = codes[int(value)]
        except KeyError, TypeError, ValueError:
            row.code = ""
    title = f"Cut the first slides of {facts.number}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(
        request,
        "histology/cut_case_form.html",
        {
            "page_title": title,
            "case": facts,
            "form": form,
            "counts": counts,
            "note": _case_note(uncut),
            "retired": not uncut,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )
