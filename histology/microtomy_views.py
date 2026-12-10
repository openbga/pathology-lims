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
    refresh_stain,
)
from .microtomy import Cut, cut_slides, prepare_from_part, stain_changed
from .permissions import CUT_ROLES, require_cutter
from .selectors import case_blocks, case_slides, microtomy_queue
from .staining_views import case_note

QUEUE_COLUMNS = {
    "priority": "queue_rank",
    "number": "part__case__number",
    "received": "part__case__received_at",
}


def _slides_url(pk):
    return reverse("histology:slides", kwargs={"pk": pk})


def _errors(form, exc):
    """The refusal's messages on the form, each once (the redraw may have said it already)."""
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            field = name if name in form.fields else None
            shown = form.errors.get(field or "__all__", [])
            for error in errors:
                if error not in shown:
                    form.add_error(field, error)
    else:
        form.add_error(None, exc)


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


def _fresh(request, pk):
    """The case's blocks and slides read again, after a save was refused: the refusal may come
    from a change committed after the page's first reading, and the form is drawn from what is
    there now."""
    with one_reading():
        _reader, _facts, parts, blocks, slides = _reading(request, pk)
    return parts, blocks, slides


def _say_stain_changed(form, changed):
    """The redraw moved the stain option to a revision the person has not seen: say so on the
    field, unless the refusal already does (the stain's own check), so the next save records only
    what the page has shown them."""
    if changed is not None and "stain" not in form.errors:
        form.add_error("stain", stain_changed(changed))


def _redraw(form_class, data, first):
    """The form drawn again with the numbers the slides would take now (`first`), and whether they
    moved since the form was drawn. A stain changed since the page was drawn is shown as it is
    now, with a message saying so (never moved silently)."""
    moved = data.get("first") != str(first)
    if moved:
        data = data.copy()
        data["first"] = str(first)
    data, changed = refresh_stain(data)
    form = form_class(data)
    form.is_valid()
    _say_stain_changed(form, changed)
    return form, moved


@require_http_methods(["GET", "POST"])
@login_required
def cut_block(request, pk, block_pk):
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        require_cutter(reader)
        block = next((row for row in blocks if row.pk == block_pk), None)
        if block is None:
            raise Http404("No such block in this case.")
        # The numbers and the stain options the form shows come from this one reading.
        first = _next(slides, block=block.pk)
        form = CutForm(initial={"first": first})
    if block.withdrawn:
        note = case_note(facts)
        messages.info(request, f"Block {block.code} was withdrawn. No slide is cut from it. {note}")
        return redirect(_slides_url(pk))
    if request.method == "POST":
        posted = CutForm(request.POST)
        refused = None
        if posted.is_valid():
            try:
                made = cut_slides(
                    actor=request.user,
                    case_id=pk,
                    cuts=[
                        Cut(block.pk, posted.cleaned_data["first"], posted.cleaned_data["count"])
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
        # Drawn again from what is there now: the block (withdrawn meanwhile, the form is shown
        # without its button), its next number and the stain options, from one reading.
        with one_reading():
            _reader, facts, _parts, blocks, slides = _reading(request, pk)
            block = next(row for row in blocks if row.pk == block_pk)
            first = _next(slides, block=block.pk)
            form, moved = _redraw(CutForm, request.POST, first)
        if refused is not None:
            _errors(form, refused)
        elif block.withdrawn:
            form.add_error(
                None,
                f"Block {block.code} was withdrawn by {block.withdrawn_by} meanwhile: no slide is "
                "cut from it.",
            )
        elif moved:
            form.add_error(None, f"Slides were cut from block {block.code} meanwhile.")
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
            "note": _numbers_note(f"{block.code}-{first}"),
            "form": form,
            "retired": block.withdrawn,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )


@require_http_methods(["GET", "POST"])
@login_required
def prepare_part(request, pk, part_pk):
    with one_reading():
        reader, facts, parts, _blocks, slides = _reading(request, pk)
        require_cutter(reader)
        part = next((row for row in parts if row.pk == part_pk), None)
        if part is None:
            raise Http404("No such part in this case.")
        # The numbers and the stain options the form shows come from this one reading.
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
            form, moved = _redraw(PreparationForm, request.POST, first)
        if refused is not None:
            _errors(form, refused)
        elif moved:
            form.add_error(None, f"Preparations of part {part.designator} were made meanwhile.")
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


def _open_rows(posted, open_now, codes):
    """The posted whole-case form without the rows of blocks no longer without slides (cut or
    withdrawn since the form was drawn), the others as typed; and the codes of those left out."""
    data = posted.copy()
    rows = []
    gone = []
    total = whole_number(posted.get("cut-TOTAL_FORMS"), max_digits=3) or 0
    for index in range(min(total, 500)):
        row = {name: posted.get(f"cut-{index}-{name}") for name in ("block", "first", "count")}
        block = whole_number(row["block"])
        if block is not None and block not in open_now and block in codes:
            gone.append(codes[block])
            continue
        rows.append(row)
    for key in [key for key in data if key.startswith("cut-")]:
        del data[key]
    data["cut-TOTAL_FORMS"] = str(len(rows))
    data["cut-INITIAL_FORMS"] = str(len(rows))
    for index, row in enumerate(rows):
        for name, value in row.items():
            if value is not None:
                data[f"cut-{index}-{name}"] = value
    return data, gone


def _case_redraw(request, pk, codes, counts):
    """The whole-case form after a refusal, drawn from the blocks as they are now: the rows of the
    blocks still without slides keep their counts as typed, a block cut or withdrawn meanwhile is
    left out and named, and the kind and stain stay as chosen."""
    _parts, blocks, slides = _fresh(request, pk)
    cut = {slide.block_pk for slide in slides}
    open_now = {block.pk for block in blocks if not block.withdrawn and block.pk not in cut}
    kept, gone = [], []
    for row in counts.forms:
        data = row.cleaned_data if hasattr(row, "cleaned_data") else {}
        block = data.get("block")
        if block in open_now:
            kept.append({"block": block, "first": 1, "count": data.get("count", 1)})
        elif block in codes:
            gone.append(codes[block])
    data = request.POST.copy()
    for key in [key for key in data if key.startswith("cut-")]:
        del data[key]
    data["cut-TOTAL_FORMS"] = str(len(kept))
    data["cut-INITIAL_FORMS"] = str(len(kept))
    for index, row in enumerate(kept):
        for name, value in row.items():
            data[f"cut-{index}-{name}"] = str(value)
    data, changed = refresh_stain(data)
    form = CaseCutForm(data)
    form.is_valid()
    _say_stain_changed(form, changed)
    counts = BlockCounts(data, prefix="cut")
    counts.is_valid()
    if gone:
        form.add_error(
            None,
            f"Left out, as slides were cut from them or they were withdrawn meanwhile: "
            f"{', '.join(sorted(gone))}. The other rows are kept as you typed them.",
        )
    return form, counts


@require_http_methods(["GET", "POST"])
@login_required
def cut_case(request, pk):
    with one_reading():
        reader, facts, _parts, blocks, slides = _reading(request, pk)
        require_cutter(reader)
        cut = {slide.block_pk for slide in slides}
        uncut = [block for block in blocks if not block.withdrawn and block.pk not in cut]
        initial = [{"block": block.pk, "first": 1, "count": 1} for block in uncut]
        # The blocks the form lists and its stain options come from this one reading.
        form = CaseCutForm()
        counts = BlockCounts(initial=initial, prefix="cut")
    if not uncut and request.method == "GET":
        messages.info(request, f"Every block of this case has slides. {case_note(facts)}")
        return redirect(_slides_url(pk))
    codes = {block.pk: block.code for block in blocks}
    if request.method == "POST":
        form = CaseCutForm(request.POST)
        counts = BlockCounts(request.POST, prefix="cut")
        if form.is_valid() & counts.is_valid():
            rows = [row for row in counts.cleaned_data if row]
            try:
                made = cut_slides(
                    actor=request.user,
                    case_id=pk,
                    cuts=[Cut(row["block"], row["first"], row["count"]) for row in rows],
                    kind=form.cleaned_data["kind"],
                    **form.stain_arguments(),
                )
            except ValidationError as exc:
                with one_reading():  # the blocks as they are now and the stain options together
                    form, counts = _case_redraw(request, pk, codes, counts)
                _errors(form, exc)
            else:
                count = len(made)
                label = case_label(facts.number, facts.is_demonstration)
                messages.success(request, f"{count} slide{'s' * (count != 1)} cut for {label}.")
                return redirect(_slides_url(pk))
        else:
            # A field to correct: drawn from what was posted and from one reading of what is there
            # now. A block cut or withdrawn meanwhile is left out and named, the other rows keep
            # what was typed and their errors, and a stain changed meanwhile is shown as it is now
            # and said so, like every other redraw.
            with one_reading():
                _reader, _facts, _parts, blocks_now, slides_now = _reading(request, pk)
                cut_now = {slide.block_pk for slide in slides_now}
                open_now = {
                    block.pk
                    for block in blocks_now
                    if not block.withdrawn and block.pk not in cut_now
                }
                data, gone = _open_rows(request.POST, open_now, codes)
                data, changed = refresh_stain(data)
                form = CaseCutForm(data)
                form.is_valid()
                counts = BlockCounts(data, prefix="cut")
                counts.is_valid()
            if changed is not None:
                _say_stain_changed(form, changed)
            if gone:
                form.add_error(
                    None,
                    f"Left out, as slides were cut from them or they were withdrawn meanwhile: "
                    f"{', '.join(sorted(gone))}. The other rows are kept as you typed them.",
                )
        for error in counts.non_form_errors():
            form.add_error(None, error)
    # Each row named by its block (a row naming a block of another case names none).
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
            "crumbs": _crumbs(facts, title),
            "cancel_url": _slides_url(pk),
            "submit_label": "Record slides",
        },
    )
