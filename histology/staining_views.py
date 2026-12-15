"""Staff pages of staining and checking: the Staining and checking queue, a case's Staining and
checking page with its slides and their steps, and the forms that record slides stained and
checked (ticked, or one slide by its identifier typed or scanned), reject a slide, cut a rejected
slide again, send a case ready for review back to histology and mark it ready again. No portal
page.

Every staff role reads the queue and a case's page, as it reads the case
(cases.selectors.readable_cases). Histotechnologists and supervisors record the steps, reject and
cut again, and mark a case ready again; pathologists, pathologists' assistants and supervisors send
a case back (histology.permissions; histology.checking and histology.microtomy check again on the
account as they hold it).

Each page is drawn from one reading (core.concurrency.one_reading): what it offers, and the
revision or number a form carries, come from that reading, and the service decides again under
its locks. A refused save draws the page again from a fresh reading, with what the person ticked
or typed kept where it still applies.

Patient information. These pages name the case by number and its blocks and slides by their
identifiers, with the case's priority and receipt; they show no patient detail. Opening a case's
page or one of its forms is noted (core.access, kind "record") like the case's other pages.

Every address names the case and the slide within it; a slide of another case answers as not
found, and the service refuses it again under its locks.
"""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods, require_POST

from accounts.roles import require_role
from cases.closing import refuses_closed
from cases.models import Case, Part, case_label
from cases.selectors import case_facts, readable_cases
from cases.status import is_closed, status_of
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from cytology import coverage
from cytology.permissions import can_review
from cytology.primary import primary_state
from further_work.links import pinned_revision
from further_work.status import FURTHER_WORK
from intraoperative.selectors import frozen_block_ids
from referrals.guards import RETURN_FIRST
from requisitions.selectors import part_statuses

from .checking import (
    CONTROLS_CHANGED,
    WORK_MOVED,
    histology_work,
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    rejection_orders,
    rejection_token,
    send_back,
)
from .forms import (
    ReadyAgainForm,
    RecutForm,
    RejectForm,
    ScanForm,
    SendBackForm,
    SlideStepForm,
)
from .microtomy import cut_again, replacement_kind
from .models import SlideKind
from .permissions import CUT_ROLES, SEND_BACK_ROLES, require_cutter
from .queues import STAINING_FILTERS
from .redraw import (
    REJECTED_PART,
    changed_while_saving,
    claim_given,
    clear_errors,
    full,
    full_message,
    incomplete,
    input_errors,
    numbers_moved,
    retire_drawn,
    say_stain,
    stain_now,
)
from .selectors import (
    case_blocks,
    case_send_backs,
    case_slides,
    control_links,
    slide_by_identifier,
    uncut_blocks,
)
from .selectors import staining_queue as queue_rows
from .status import READY_FOR_REVIEW, slides_complete

QUEUE_COLUMNS = {
    "priority": "queue_rank",
    "number": "case_number",
    "received": "received",
}


def _page_url(pk):
    return reverse("histology:staining-case", kwargs={"pk": pk})


def _errors(form, exc):
    """The refusal's messages on the form, each once."""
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


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def queue(request):
    with one_reading():
        reader = reading_account(request)
        readable_cases(reader)  # a portal or role-less account is refused here
        return list_response(
            request,
            queryset=queue_rows(reader),
            columns=QUEUE_COLUMNS,
            default_sort="priority",
            template="histology/staining_queue.html",
            title="Staining and checking",
            placeholder="Case number",
            inline=("priority", "ahead", "waiting"),
            extra=menu_reading(request, reader),
            **STAINING_FILTERS,
        )


def _reading(request, pk):
    """The case's facts, blocks, slides and send-backs, read together (inside one_reading)."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    return (
        reader,
        facts,
        case_blocks(reader, pk),
        case_slides(
            reader,
            pk,
            with_orders=facts.status == FURTHER_WORK,
            with_rejection=not is_closed(facts.status),
        ),
        case_send_backs(reader, pk),
    )


def _summary(reader, facts, blocks, slides, send_backs, statuses):
    """What the page says of the case's slides, from one reading."""
    expected = [
        slide
        for slide in slides
        if not (slide.outside or slide.unstained or slide.rejected or slide.part_rejected)
    ]
    to_stain = [slide for slide in slides if slide.to_stain]
    to_check = [slide for slide in slides if slide.to_check]
    checkable = any(slide.can_check for slide in to_check)
    to_cut_again = [slide for slide in slides if slide.awaiting_cut_again]
    open_send_back = next((row for row in send_backs if row.is_open), None)
    # Use exactly the predicate that will be checked under lock. Counting
    # outstanding steps alone misses parts with no preparation and cell blocks
    # with only rejected or set-aside slides.
    progress = (
        readable_cases(reader)
        .filter(pk=facts.pk)
        .values(complete=slides_complete(), screening_pending=coverage.pending_screening())
        .get()
    )
    if facts.cytology_workflow:
        progress["can_review_cytology"] = can_review(reader)
        # Name missing work from the same projected rows. A requested recut
        # already has its own action and must not be replaced by an ordinary cut.
        active = [b for b in blocks if not b.withdrawn and not b.part_rejected]
        remaining = {pk: row.designator for pk, row in statuses.items() if not row.rejected}
        planned = expected + [slide for slide in to_cut_again if not slide.unstained]
        prepared = {b.part_pk for b in active} | {slide.part_pk for slide in planned}
        supplied = {slide.block_pk for slide in planned}
        progress["no_remaining_parts"] = not remaining
        progress["to_prepare"] = [label for pk, label in remaining.items() if pk not in prepared]
        uncut = [block for block in active if block.pk not in supplied]
    else:
        uncut = uncut_blocks(blocks, slides)
    if facts.consultation_workflow:
        active = [b for b in blocks if not b.withdrawn and not b.part_rejected]
        supplied = {
            slide.block_pk
            for slide in slides
            if not slide.unstained and (not slide.rejected or slide.awaiting_cut_again)
        }
        progress["missing_blocks"] = [b for b in active if b.received and b.pk not in supplied]
        uncut = [b for b in uncut if not b.received]
        groups = set(
            Part.objects.filter(pk__in=statuses, containers=None).values_list("pk", flat=True)
        )
        progress["to_gross"] = [
            row.designator
            for pk, row in statuses.items()
            if pk not in groups and not row.rejected and not row.grossed
        ]
        present = {block.part_pk for block in active} | {
            slide.part_pk for slide in slides if not slide.rejected and not slide.unstained
        }
        progress["empty_groups"] = [
            row.designator
            for pk, row in statuses.items()
            if pk in groups and pk not in present and not row.rejected
        ]
    if facts.gynecology_workflow:
        progress["can_review_cytology"] = can_review(reader)
        progress["gynecology_blockers"] = primary_state(facts.pk).blockers
    return {
        "uncut": uncut,
        "expected": expected,
        "checked_count": sum(1 for slide in expected if slide.checked_at is not None),
        "to_stain": to_stain,
        "stainable": any(not slide.out for slide in to_stain),
        "to_check": to_check,
        "checkable": checkable,
        "to_cut_again": to_cut_again,
        "open_send_back": open_send_back,
        **progress,
    }


def _context(request, reader, facts, blocks, slides, send_backs, **forms):
    roles = menu_reading(request, reader)
    held = roles["user_roles"]
    statuses = part_statuses(reader, facts.pk)
    summary = _summary(reader, facts, blocks, slides, send_backs, statuses)
    # A closed case takes no work (cases.services): its page offers none.
    closed = is_closed(facts.status)
    can_check = bool(held.intersection(CUT_ROLES)) and not closed
    ready = facts.status == READY_FOR_REVIEW
    open_send_back = summary["open_send_back"]
    selected = forms.pop("selected", {})
    scan_form = forms.get("scan_form") or ScanForm()
    blocked = any(slide.control and slide.control.blocked for slide in slides) or any(
        slide.out or slide.block_out for slide in summary["to_check"]
    )
    if forms.get("focus_scan"):
        # Back from checking a slide by its identifier: the field is ready for the next one.
        scan_form.fields["identifier"].widget.attrs["autofocus"] = True
    return {
        "page_title": f"Staining and checking · {facts.number}",
        "list_url": reverse("histology:staining"),
        "case": facts,
        "slides": slides,
        "frozen_blocks": frozen_block_ids(reader, facts.pk)
        if blocks and facts.intraoperative_count
        else (),
        "holding": any(row.holding for row in statuses.values()),
        "has_rejection": any(row.rejected for row in statuses.values()),
        "send_backs": send_backs,
        "closed": closed,
        "can_check": can_check,
        "can_send_back": ready and bool(held.intersection(SEND_BACK_ROLES)),
        "can_ready_again": can_check and open_send_back is not None and summary["complete"],
        "ready_again_form": ReadyAgainForm(
            initial={"send_back": open_send_back.pk if open_send_back else None}
        ),
        "stained_form": forms.get("stained_form") or SlideStepForm(prefix="stained"),
        "checked_form": forms.get("checked_form") or SlideStepForm(prefix="checked"),
        "scan_form": scan_form,
        "show_scan": can_check
        and (summary["checkable"] or (not blocked and not facts.consultation_workflow)),
        "stained_selected": selected.get("stained", []),
        "checked_selected": selected.get("checked", []),
        "focus_scan": bool(forms.get("focus_scan")),
        **summary,
        **control_links(reader, (slide.control for slide in slides)),
        **roles,
    }


def _render_page(request, pk, **forms):
    """The case's page drawn from one reading, its access noted."""
    with one_reading():
        reader, facts, blocks, slides, send_backs = _reading(request, pk)
        context = _context(request, reader, facts, blocks, slides, send_backs, **forms)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "histology/case_staining.html", context)


@transaction.non_atomic_requests
@login_required
def case_page(request, pk):
    return _render_page(request, pk, focus_scan=request.GET.get("scan") == "1")


def case_note(facts):
    """The case a notice is about, marked when it is a demonstration: a notice is shown on the next
    page of the session, which may be another case's (rule: demonstration values are marked
    wherever they are shown, messages included)."""
    return f"Case {case_label(facts.number, facts.is_demonstration)}."


def _notify(request, level, facts, text):
    getattr(messages, level)(request, f"{text} {case_note(facts)}")


def _step(request, pk, *, prefix, service, done):
    """Record the ticked slides stained or checked; a refusal draws the page again from a fresh
    reading, the ticks kept, with the reason in the step's panel."""
    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk)
        if facts is None:
            raise Http404("No such case.")
        require_cutter(reader)
    form = SlideStepForm(request.POST, prefix=prefix)
    if form.is_valid():
        try:
            made = service(actor=request.user, case_id=pk, slides=form.cleaned_data["slides"])
        except ValidationError as exc:
            _errors(form, exc)
        else:
            count = len(made)
            with one_reading():
                rows = case_slides(reading_account(request), pk)
            codes = {slide.pk: slide.code for slide in rows}
            names = ", ".join(codes.get(slide.pk, "") for slide in made)
            _notify(
                request, "success", facts, f"{count} slide{'s' * (count != 1)} {done}: {names}."
            )
            return redirect(_page_url(pk))
    ticked = [str(value) for value in request.POST.getlist(f"{prefix}-slides")]
    return _render_page(request, pk, **{f"{prefix}_form": form, "selected": {prefix: ticked}})


@require_POST
@transaction.non_atomic_requests
@login_required
@refuses_closed
def stained(request, pk):
    return _step(request, pk, prefix="stained", service=record_stained, done="recorded stained")


@require_POST
@transaction.non_atomic_requests
@login_required
@refuses_closed
def checked(request, pk):
    return _step(request, pk, prefix="checked", service=record_checked, done="recorded checked")


@require_POST
@transaction.non_atomic_requests
@login_required
@refuses_closed
def scan(request, pk):
    """One slide checked by its identifier; the page comes back with the identifier field ready
    for the next slide."""
    with one_reading():
        reader, facts, _blocks, slides, _send_backs = _reading(request, pk)
        require_cutter(reader)
    form = ScanForm(request.POST)
    if form.is_valid():
        row, problem = slide_by_identifier(slides, facts.number, form.cleaned_data["identifier"])
        if problem:
            form.add_error("identifier", problem)
        else:
            try:
                record_checked(actor=request.user, case_id=pk, slides=[row.pk], by_scan=True)
            except ValidationError as exc:
                for error in exc.messages:
                    form.add_error("identifier", error)
            else:
                _notify(request, "success", facts, f"Slide {row.code} recorded checked.")
                return redirect(f"{_page_url(pk)}?scan=1")
    return _render_page(request, pk, scan_form=form, focus_scan=True)


def _crumbs(facts, current):
    return [
        ("Staining and checking", reverse("histology:staining")),
        (facts.number, _page_url(facts.pk)),
        (current, None),
    ]


def _slide(request, pk, slide_pk):
    """The case's facts and the slide `slide_pk` of it, with the case's slides, from one reading."""
    reader, facts, _blocks, slides, _send_backs = _reading(request, pk)
    slide = next((row for row in slides if row.pk == slide_pk), None)
    if slide is None:
        raise Http404("No such slide in this case.")
    return reader, facts, slide, slides, control_links(reader, (slide.control,))


def _rejected_by(slide):
    return f"Slide {slide.code} was rejected by {slide.rejected_by} at " + timezone.localtime(
        slide.rejected_at
    ).strftime("%Y-%m-%d %H:%M")


def _rejection_claims(reader, case_id, slide, orders):
    history = slide.control.history if slide.control else ()
    return {
        "expected_revision": str(slide.revision),
        "seen_controls": rejection_token(reader, case_id, slide, history, orders=orders),
    }


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def reject(request, pk, slide_pk):
    """Reject a slide. A form posted and not saved is drawn again from one reading taken after the
    attempt (histology.redraw): the slide and its control history as they are then. Once the
    slide is rejected, by this save or someone else's, the form is drawn retired, the reason as
    typed."""
    with one_reading():
        reader, facts, slide, _slides, links = _slide(request, pk, slide_pk)
        require_cutter(reader)
        if request.method == "GET":
            orders = rejection_orders(reader, pk, slide.pk)
    if slide.rejected and not slide.part_rejected and request.method == "GET":
        _notify(request, "info", facts, f"Slide {slide.code} was rejected already.")
        return redirect(_page_url(pk))
    if request.method == "POST":
        form = RejectForm(request.POST, recut=slide.recut_source)
        refused = None
        if not (slide.part_rejected or slide.rejection_blocked) and form.is_valid():
            try:
                reject_slide(
                    actor=request.user,
                    case_id=pk,
                    slide_id=slide.pk,
                    expected_revision=form.cleaned_data["expected_revision"],
                    seen_controls=form.cleaned_data["seen_controls"],
                    reason=form.cleaned_data["reason"],
                    to_cut_again=form.cleaned_data["to_cut_again"] == "yes",
                )
            except ValidationError as exc:
                refused = exc
            else:
                again = form.cleaned_data["to_cut_again"] == "yes"
                what = "to cut again" if again else "not cut again"
                _notify(request, "success", facts, f"Slide {slide.code} rejected, {what}.")
                return redirect(_page_url(pk))
        with one_reading():
            reader, facts, slide, _slides, links = _slide(request, pk, slide_pk)
            require_cutter(reader)
            orders = rejection_orders(reader, pk, slide.pk)
        claims = _rejection_claims(reader, pk, slide, orders)
        incomplete_claim = any(name in form.errors for name in claims)
        if incomplete_claim or any(
            request.POST.get(name) != value for name, value in claims.items()
        ):
            data = request.POST.copy()
            for name, value in claims.items():
                data[name] = value
            form = RejectForm(data, recut=slide.recut_source)
            form.is_valid()
        # A retired form takes no step: the refusal's account of the entries no longer applies.
        retired = slide.rejected or slide.part_rejected or slide.rejection_blocked
        state = refused is not None and not retired and input_errors(form, refused)
        if slide.part_rejected:
            clear_errors(form)
            form.add_error(None, REJECTED_PART)
        elif slide.rejection_blocked:
            clear_errors(form)
        elif slide.rejected:
            form.add_error(None, f"{_rejected_by(slide)}: it has no further step.")
        elif incomplete_claim:
            form.add_error(None, incomplete("the slide"))
        elif request.POST["expected_revision"] != claims["expected_revision"]:
            form.add_error(
                None,
                f"Slide {slide.code} was changed by someone else meanwhile: it is now "
                f"{slide.step.lower()}. Check it before you reject it.",
            )
        elif request.POST["seen_controls"] != claims["seen_controls"]:
            form.add_error(None, CONTROLS_CHANGED)
        elif getattr(refused, "code", None) == "out":
            form.add_error(
                None, "A send-out prevented this rejection. Review the slide before saving again."
            )
        elif state:
            form.add_error(None, changed_while_saving("the slide"))
    else:
        form = RejectForm(
            initial=_rejection_claims(reader, pk, slide, orders), recut=slide.recut_source
        )
        if slide.part_rejected:
            form = retire_drawn(form, REJECTED_PART)
    title = f"Reject slide {slide.code}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/reject_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": slide,
            "form": form,
            "ordered_output": orders[0],
            "source_count": len(orders[1]),
            "retired": slide.rejected or slide.part_rejected or slide.rejection_blocked,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _page_url(pk),
            "submit_label": "Reject slide",
            **links,
        },
    )


def _next_number(slides, slide):
    if slide.block_pk is not None:
        taken = [row.number for row in slides if row.block_pk == slide.block_pk]
    else:
        taken = [
            row.number for row in slides if row.part_pk == slide.part_pk and row.block_pk is None
        ]
    return max(taken, default=0) + 1


def _source(slide):
    """Where a slide is cut again from: its block's code (A1) or its part's letter (A)."""
    return slide.code.rsplit("-", 1)[0]


NO_STAIN_OFFERED = (
    "The stain catalog offers no stain to choose for the new slide: it can be cut again once a "
    "supervisor makes a stain available."
)


def _source_label(slide):
    return "Block" if slide.block_pk is not None else "Part"


def _not_waiting(slide):
    if slide.part_rejected:
        return REJECTED_PART
    if slide.replaced_by:
        return f"Slide {slide.code} was cut again already, as {slide.replaced_by}."
    return f"Slide {slide.code} is not waiting to be cut again."


def _retired_form(message):
    """A retired form without fields: only why its step is no longer possible."""
    form = forms.Form(data={})
    form.is_valid()
    form.add_error(None, message)
    return form


def _recut_options(reader, slide):
    """Bind the replacement to the order shown for this scoped, immutable slide."""
    linked, revision = pinned_revision(slide.pk)
    options = {"unstained": slide.unstained, "stain_id": slide.stain_id}
    if linked:
        sequence = revision.sequence if revision else None
        options["sequence"] = sequence
        options["order_claim"] = salted_hmac(
            "histology.ordered-recut", f"{reader.pk}.{slide.pk}.{sequence}", algorithm="sha256"
        ).hexdigest()
    return options


def _order_matches(data, form):
    if not form.order_claim:
        return "ordered" not in data
    claims = data.getlist("ordered")
    return (
        len(claims) == 1
        and constant_time_compare(claims[0], form.order_claim)
        and "stain" not in data
    )


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def cut_again_slide(request, pk, slide_pk):
    """Cut a rejected slide again. The next number and the stain options the form shows come from
    one reading. A form posted and not saved is drawn again from one reading taken after the
    attempt (histology.redraw). Once the slide is cut again, by this save or someone else's, or
    its block or part has the most slides it can have, the page says so and has neither fields, a
    number to write on a slide nor a button."""
    with one_reading():
        reader, facts, slide, slides, links = _slide(request, pk, slide_pk)
        require_cutter(reader)
        if not slide.recut_source:
            raise Http404("This received slide has no source block.")
        kind = replacement_kind(slide.kind, slide.block_pk is not None)
        options = _recut_options(reader, slide)
        first = _next_number(slides, slide)
        form = RecutForm(initial={"first": first}, **options)
        no_stain = form.no_stain_offered
    if not slide.awaiting_cut_again and not slide.part_rejected:
        _notify(request, "info", facts, _not_waiting(slide))
        return redirect(_page_url(pk))
    where = _source(slide)
    if request.method == "POST":
        posted = RecutForm(request.POST, **options)
        refused = None
        # A valid post not attempted because the first reading had no number or no stain to
        # offer: if the page can now take it, it says the records changed meanwhile.
        skipped = posted.is_valid() and (full(first) or no_stain or slide.block_out)
        if (
            posted.is_valid()
            and slide.awaiting_cut_again
            and not slide.block_out
            and not full(first)
            and not no_stain
            and _order_matches(request.POST, posted)
        ):
            try:
                made = cut_again(
                    actor=request.user,
                    case_id=pk,
                    slide_id=slide.pk,
                    first=posted.cleaned_data["first"],
                    ordered=bool(posted.order_claim),
                    **posted.stain_arguments(),
                )
            except ValidationError as exc:
                refused = exc
            else:
                code = f"{where}-{made.number}"
                _notify(request, "success", facts, f"Slide {slide.code} cut again as {code}.")
                return redirect(_page_url(pk))
        stain_said = None
        with one_reading():
            reader, facts, slide, slides, links = _slide(request, pk, slide_pk)
            require_cutter(reader)
            first = _next_number(slides, slide)
            options = _recut_options(reader, slide)
            current = RecutForm(initial={"first": first}, **options)
            no_stain = current.no_stain_offered
            if (
                slide.awaiting_cut_again
                and not slide.block_out
                and not full(first)
                and not no_stain
            ):
                data = request.POST.copy()
                data["first"] = str(first)
                if current.order_claim:
                    data["ordered"] = current.order_claim
                elif "ordered" in data:
                    data.pop("ordered")
                    if not slide.unstained:
                        data["stain"] = current["stain"].value() or ""
                elif not slide.unstained:
                    data, stain_said = stain_now(data)
                form = RecutForm(data, **options)
                form.is_valid()
        if not slide.awaiting_cut_again:
            form = _retired_form(_not_waiting(slide))
        elif slide.block_out:
            form = _retired_form(RETURN_FIRST)
        elif full(first):
            form = _retired_form(full_message(f"{_source_label(slide)} {where}"))
        elif no_stain:
            form = _retired_form(NO_STAIN_OFFERED)
        else:
            form.errors.pop("first", None)  # the page's claim, not an entry
            state = refused is not None and input_errors(form, refused)
            say_stain(form, stain_said)
            order_changed = not _order_matches(request.POST, form)
            if order_changed:
                form.add_error(
                    None,
                    "This form no longer matches the further work order. "
                    "Review the replacement slide before saving.",
                )
            posted_first = request.POST.get("first")
            if not claim_given(RecutForm.base_fields["first"], posted_first):
                form.add_error(None, incomplete("the slide"))
            elif posted_first != str(first):
                label = f"{_source_label(slide)} {where}"
                form.add_error(None, numbers_moved(label, where, first, posted_first))
            elif (state or skipped) and stain_said is None and not order_changed:
                form.add_error(None, changed_while_saving("the slides or the stain catalog"))
    elif slide.part_rejected:
        form = _retired_form(REJECTED_PART)
    elif slide.block_out:
        form = _retired_form(RETURN_FIRST)
    elif full(first):
        form = _retired_form(full_message(f"{_source_label(slide)} {where}"))
    elif no_stain:
        form = _retired_form(NO_STAIN_OFFERED)
    retired = not slide.awaiting_cut_again or slide.block_out or full(first) or no_stain
    title = f"Cut slide {slide.code} again"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/cut_again_form.html",
        {
            "page_title": title,
            "case": facts,
            "target": slide,
            "kind_label": SlideKind(kind).label,
            "new_code": f"{where}-{first}",
            "retired": retired,
            "form": form,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _page_url(pk),
            "submit_label": "Record the slide",
            **links,
        },
    )


def handoffs_of(send_backs):
    """The case's send-back steps from its rows (histology.checking.handoffs): each send-back and
    each ready again."""
    return len(send_backs) + sum(1 for row in send_backs if row.resolved_at is not None)


def handoff_text(send_backs):
    """The case's latest send-back in words, from the rows the page shows."""
    if not send_backs:
        return "it has never been sent back to histology"
    latest = send_backs[-1]
    when = timezone.localtime(latest.sent_at).strftime("%Y-%m-%d %H:%M")
    sent = f"it was sent back to histology by {latest.sent_by} at {when}"
    if latest.resolved_at is None:
        return f"{sent} and is still there"
    ready = timezone.localtime(latest.resolved_at).strftime("%Y-%m-%d %H:%M")
    return f"{sent} and marked ready again by {latest.resolved_by} at {ready}"


def _send_back_reading(request, pk):
    """The case's facts, its send-backs and its histology work (histology.checking.histology_work),
    read together, the reader's role checked on that reading."""
    with one_reading():
        reader, facts, _blocks, _slides, send_backs = _reading(request, pk)
        require_role(reader, *SEND_BACK_ROLES)
        work = histology_work(pk)
    return facts, send_backs, work


@require_http_methods(["GET", "POST"])
@login_required
@refuses_closed
def send_back_case(request, pk):
    """Send a ready case back to histology. The form carries the case's send-backs and its
    histology work as the page read them (`seen_handoffs`, `seen_work`, histology.checking). A form
    posted and not saved is drawn again from one reading taken after the attempt
    (histology.redraw), saying what changed: ready with no open send-back, it carries that
    reading's claims; otherwise it is drawn retired, the reason as typed and no claim, so it is
    never saved. Posting a page again (a reload) whose case has changed since is refused too: its
    claims no longer match."""
    facts, send_backs, work = _send_back_reading(request, pk)
    if facts.status != READY_FOR_REVIEW and request.method == "GET":
        _notify(
            request, "info", facts, "This case is not ready for review, so it is not sent back."
        )
        return redirect(_page_url(pk))
    claims = ("seen_handoffs", "seen_work")
    if request.method == "POST":
        form = SendBackForm(request.POST)
        refused = None
        if form.is_valid():
            try:
                send_back(
                    actor=request.user,
                    case_id=pk,
                    reason=form.cleaned_data["reason"],
                    seen_handoffs=form.cleaned_data["seen_handoffs"],
                    seen_work=form.cleaned_data["seen_work"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                label = case_label(facts.number, facts.is_demonstration)
                messages.success(request, f"{label} sent back to histology.")
                return redirect(_page_url(pk))
        facts, send_backs, work = _send_back_reading(request, pk)
        open_now = next((row for row in send_backs if row.is_open), None)
        retired = facts.status != READY_FOR_REVIEW or open_now is not None
        now = {"seen_handoffs": str(handoffs_of(send_backs)), "seen_work": str(work)}
        drawn = {name: "" if retired else now[name] for name in claims}
        posted = {name: request.POST.get(name) for name in claims}
        if posted != drawn:
            data = request.POST.copy()
            for name, value in drawn.items():
                data[name] = value
            form = SendBackForm(data)
            form.is_valid()
        for name in claims:
            form.errors.pop(name, None)  # the page's claims, never entries to correct
        state = refused is not None and input_errors(form, refused)
        if open_now is not None:
            when = timezone.localtime(open_now.sent_at).strftime("%Y-%m-%d %H:%M")
            form.add_error(
                None,
                f"This case was sent back to histology by {open_now.sent_by} at {when} and is "
                "still there: it is not sent back again.",
            )
        elif retired:
            form.add_error(
                None,
                "This case is not ready for review, so it is not sent back. It is "
                f"{facts.status_label.lower()}.",
            )
        elif not all(claim_given(SendBackForm.base_fields[n], v) for n, v in posted.items()):
            form.add_error(None, "This form is out of date: check the case, then send it back.")
        elif posted["seen_handoffs"] != now["seen_handoffs"]:
            form.add_error(
                None,
                f"This case's send-backs changed after this page was drawn: "
                f"{handoff_text(send_backs)}. Check the case before you send it back.",
            )
        elif posted["seen_work"] != now["seen_work"]:
            form.add_error(None, WORK_MOVED)
        elif state:
            form.add_error(
                None,
                "Nothing was saved: this case changed while you were saving. It is ready for "
                "review now: check it, then send it back.",
            )
    else:
        retired = False
        form = SendBackForm(initial={"seen_handoffs": handoffs_of(send_backs), "seen_work": work})
    title = f"Send {facts.number} back to histology"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(
        request,
        "histology/send_back_form.html",
        {
            "page_title": title,
            "case": facts,
            "ready": facts.status == READY_FOR_REVIEW,
            "retired": retired,
            "form": form,
            "crumbs": _crumbs(facts, title),
            "cancel_url": _page_url(pk),
            "submit_label": "Send back to histology",
        },
    )


@require_POST
@transaction.non_atomic_requests
@login_required
@refuses_closed
def ready_again(request, pk):
    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk)
        if facts is None:
            raise Http404("No such case.")
        require_cutter(reader)
    form = ReadyAgainForm(request.POST)
    if not form.is_valid():
        _notify(
            request, "error", facts, "Reopen the page and try again: the request was incomplete."
        )
        return redirect(_page_url(pk))
    try:
        mark_ready_again(
            actor=request.user, case_id=pk, send_back_id=form.cleaned_data["send_back"]
        )
    except ValidationError as exc:
        for error in exc.messages:
            _notify(request, "error", facts, error)
    else:
        with one_reading():
            ready = status_of(reading_account(request), pk) == READY_FOR_REVIEW
        message = "The case is ready for review again." if ready else "The send-back was resolved."
        _notify(request, "success", facts, message)
    return redirect(_page_url(pk))
