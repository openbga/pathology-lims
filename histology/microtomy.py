"""Cutting slides from blocks, making slides from a part directly (touch and smear
preparations), and cutting a rejected slide again in its place (cut_again; histology.checking
rejects it). Each change holds the acting account, checks its role on that reading, locks what
it decides from, and records an attributed audit event in the same transaction, at READ COMMITTED.

Lock order (cases.services, for every app working on a case):

1. the acting account (accounts.acting.hold_actors);
2. the stains the change names, FOR SHARE, all in one jobs.locks.share_lock call (ascending id),
   before the case (catalog.services, the caller's contract; cases.services step 5); the stain's
   current revision is read under that lock, so a change of the stain under way is waited for and
   a retired stain is refused. Further work uses the immutable revision on the order instead;
3. the case row FOR UPDATE, then its parts in letter order (cases.services.lock_case_parts): every
   slide of a case is added under the case row, so two people cutting on one block queue there and
   the second reads the numbers the first committed;
4. the blocks named, by id, FOR SHARE: a block being withdrawn waits for the cut (and a withdrawal
   committed first is seen, and refused here).

Slide numbers. A block's next slide number is one more than its highest; a part's own preparations
are numbered apart from its blocks' slides (A-1, A-2). Both are read under the case lock that every
slide addition takes; the database refuses a slide whose number is not the next of its block or
part, and slides are never deleted, so a number is never given twice. The form that cuts slides
sends back the first number it showed for each block or part (`first`): when someone cut on it
meanwhile the numbers are no longer those written on the slides, and the change is refused.

The right record. Every change names the case and the blocks or part within it; a block or part of
another case, and a withdrawn block, are refused before anything is changed.

A closed case. A case at a closed stage (Signed out) takes no more work: the case lock
(cases.services.lock_case_parts) refuses it, with CLOSED, for every change here.

Patient information. Nothing here reads or copies a patient's details.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from accounts.acting import hold_actors, scope
from cases import stages
from cases.models import Case, Part
from cases.selectors import readable_cases
from cases.services import lock_case_parts
from catalog.models import Stain
from catalog.selectors import current_revision, stain_as_frozen
from consultations.material import require_container
from consultations.return_guards import require_available
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from cytology import gynecology
from jobs.locks import share_lock
from referrals.guards import require_internal
from requisitions.status import require_material

from .models import (
    BLOCK_KINDS,
    CYTOLOGY_ONLY,
    PART_KINDS,
    Block,
    Slide,
    SlideKind,
    block_code,
    slide_code,
)
from .permissions import require_cutter
from .services import require_ordinary_material

MAX_SLIDES_AT_ONCE = 50
MAX_SLIDE_NUMBER = 32767

ISOLATION = "Slides are recorded only at READ COMMITTED isolation."
NOT_A_RECORD = "Choose a record from the list."
NOT_A_NUMBER = "Give a whole number."
NOT_ALLOWED = "Your role does not permit this action."
NO_CASE = "This case is not available."
NOTHING_TO_CUT = "Give how many slides to cut, at least one."
TOO_MANY = f"Cut at most {MAX_SLIDES_AT_ONCE} slides of one block or part at a time."
NUMBERS_FULL = f"A block or part has at most {MAX_SLIDE_NUMBER} slides."
NUMBERS_KEPT = (
    "A block or part has at most {most} slides, and the last {kept} of the numbers left are kept "
    "for slides waiting to be cut again: cut at most {room} here."
)
BLOCK_NOT_IN_CASE = "This block is not in this case."
PART_NOT_IN_CASE = "This part is not in this case."
BLOCK_WITHDRAWN = "Block {block} was withdrawn. No slide is cut from it."
BLOCK_TWICE = "Name each block once."
SLIDE_NOT_IN_CASE = "This slide is not in this case."
KIND_NOT_OFFERED = "Choose the kind of slide from the list."
NUMBERS_MOVED = (
    "Slides were added to {source} meanwhile: its next slide is now {next}, not {shown}. Check "
    "the numbers written on your slides; nothing was saved."
)
STAIN_REQUIRED = "Choose the stain."
STAIN_NOT_OFFERED = "Choose an active stain from the list."
STAIN_CHANGED = (
    "The stain was changed in the catalog after this page was drawn. It is now {name} ({code}), "
    "revision {revision}, {control}{note}. In Reference data, open Stains and review "
    "Revision {revision} for {code} before saving again."
)
NO_STAIN_WHEN_UNSTAINED = "An unstained slide has no stain."
ORDER_CHANGED = "The further work order changed. Review the replacement slide again."
ORDER_STAIN = "Use the stain revision recorded on the further work order."


@dataclass(frozen=True)
class Cut:
    """Slides to cut from one block: how many, and the number the form showed for the first."""

    block: int
    first: int
    count: int


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _pk(value, model, name):
    if hasattr(value, "_meta"):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _number(name, value, *, low=1, high=MAX_SLIDE_NUMBER):
    if type(value) is not int or not low <= value <= high:
        raise ValidationError({name: NOT_A_NUMBER})
    return value


def _kind(value, allowed):
    if not isinstance(value, str) or value not in [kind.value for kind in allowed]:
        raise ValidationError({"kind": KIND_NOT_OFFERED})
    return value


def _cuts(cuts):
    if isinstance(cuts, (str, bytes)):
        raise ValidationError({"cuts": NOT_A_RECORD})
    try:
        given = list(cuts)
    except TypeError as exc:
        raise ValidationError({"cuts": NOT_A_RECORD}) from exc
    typed = []
    for cut in given:
        if not isinstance(cut, Cut):
            raise ValidationError({"cuts": NOT_A_RECORD})
        typed.append(
            Cut(
                block=_pk(cut.block, Block, "block"),
                first=_number("first", cut.first),
                count=_number("count", cut.count, low=0, high=MAX_SLIDES_AT_ONCE),
            )
        )
    # A count of 0 cuts nothing from that block, but its row is checked like the others (the
    # block is of this case, not withdrawn, at the number the form showed): the form showed it.
    if not any(cut.count for cut in typed):
        raise ValidationError({"count": NOTHING_TO_CUT})
    if len({cut.block for cut in typed}) != len(typed):
        raise ValidationError({"cuts": BLOCK_TWICE})
    return typed


def _hold(actor):
    _read_committed()
    readings = hold_actors([actor]) if getattr(actor, "pk", None) else []
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    require_cutter(current)
    return current, readings


def _lock_case(current, case_id, part_ids):
    try:
        locked = lock_case_parts(actor=current, case_id=case_id, part_ids=part_ids)
        # Named parts are the sources of a cut, recut or direct preparation. A checker
        # locking all parts checks just the sources of its chosen slides afterwards.
        if part_ids is not None:
            require_material(case_id, part_ids)
        return locked
    except Case.DoesNotExist as exc:
        raise ValidationError(NO_CASE) from exc
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError(PART_NOT_IN_CASE) from exc
        if "case" in errors:  # a case that does not exist or the actor may not read
            raise ValidationError(NO_CASE) from exc
        raise


def _stain(kind, stain):
    """The id of the stain given (a Stain or its id), checked against the kind: an unstained slide
    has none, every other slide one."""
    if kind == SlideKind.UNSTAINED:
        if stain not in (None, ""):
            raise ValidationError({"stain": NO_STAIN_WHEN_UNSTAINED})
        return None
    if stain in (None, ""):
        raise ValidationError({"stain": STAIN_REQUIRED})
    return _pk(stain, Stain, "stain")


def _hold_stains(stain_ids):
    """Hold the stains FOR SHARE in one call (before the case: the lock order above)."""
    wanted = [pk for pk in stain_ids if pk is not None]
    if wanted and len(share_lock(Stain, wanted)) != len(set(wanted)):
        raise ValidationError({"stain": STAIN_NOT_OFFERED})


def _revision(stain_id, seen=None):
    """The stain's current revision, read under its share lock; a retired stain is refused, and so
    is one that changed after the form showed it (`seen`, the revision's sequence the form showed:
    the slide would otherwise be recorded with a stain the person did not see)."""
    if stain_id is None:
        return None
    if not Stain.objects.filter(pk=stain_id, is_active=True).exists():
        raise ValidationError({"stain": STAIN_NOT_OFFERED})
    revision = current_revision(stain_id)
    if seen is not None and revision.sequence != seen:
        raise ValidationError({"stain": stain_changed(revision)})
    return revision


def stain_changed(revision):
    """What a person is told when the stain they chose was changed after the form showed it: the
    stain as `revision` holds it now. Identify the revision even when the label, control slide
    and general note are unchanged, and direct staff to its catalog details."""
    frozen = stain_as_frozen(revision)
    return STAIN_CHANGED.format(
        name=frozen.name,
        code=frozen.code,
        revision=frozen.sequence,
        control="with a control slide" if frozen.needs_control else "without a control slide",
        note=f", note: {frozen.note}" if frozen.note else ", no note",
    )


def _audited(slide, code):
    state = snapshot(slide)
    state.update(
        part=slide.part_id,
        block=slide.block_id,
        kind=slide.kind,
        number=slide.number,
        slide=code,
        cut_at=slide.cut_at.isoformat(),
        cut_by=slide.cut_by_id,
        stain_revision=slide.stain_revision_id,
    )
    return state


def waiting(part_id, block_id):
    """How many rejected slides of a block (or of a part's own preparations, `block_id` None) wait
    to be cut again: each will take one more number from the same block or part."""
    return Slide.objects.filter(
        part_id=part_id,
        block_id=block_id,
        to_cut_again=True,
        rejected_at__isnull=False,
        replacement__isnull=True,
    ).count()


def _keep_room(part_id, block_id, first, count):
    """Refuse slides that would leave too few numbers for the slides waiting to be cut again from
    the same block or part (read under the case lock, which every cut and rejection takes)."""
    kept = waiting(part_id, block_id)
    room = MAX_SLIDE_NUMBER - kept - first + 1
    if kept and count > room:
        raise ValidationError(
            {"count": NUMBERS_KEPT.format(most=MAX_SLIDE_NUMBER, kept=kept, room=max(room, 0))}
        )


def _make(current, part, block, kind, revision, first, count, now, *, replaces=None):
    """`count` slides numbered from `first` (checked as the next by the caller); `replaces`, the
    rejected slide a single slide is cut again in place of."""
    if first + count - 1 > MAX_SLIDE_NUMBER:
        raise ValidationError({"count": NUMBERS_FULL})
    made = []
    for number in range(first, first + count):
        slide = Slide.objects.create(
            part_id=part.pk,
            block=block,
            stain_revision=revision,
            number=number,
            kind=kind,
            cut_at=now,
            cut_by=current,
            replaces=replaces,
        )
        code = slide_code(part.designator, block.number if block else None, number)
        after = _audited(slide, code)
        action = "slide.cut"
        if replaces is not None:
            action = "slide.cut_again"
            after["replaces"] = replaces.pk
        record_event(actor=current, action=action, obj=slide, after=after)
        made.append(slide)
    return made


def _next_number(part, block):
    """The next slide for this source, including every rejected slide in the numbering."""
    highest = Slide.objects.filter(part_id=part.pk, block=block).aggregate(highest=Max("number"))
    return (highest["highest"] or 0) + 1


def _check_first(part, block, first):
    """Check a single source's next number under the case lock."""
    following = _next_number(part, block)
    if following != first:
        source = block_code(part.designator, block.number) if block else part.designator
        label = f"block {source}" if block else f"part {source}"
        raise ValidationError(
            NUMBERS_MOVED.format(
                source=label, next=f"{source}-{following}", shown=f"{source}-{first}"
            )
        )


def cut_ordered_locked(*, actor, part, block, kind, revision, first):
    """Issue one new slide. The order service holds the actor, open case, active
    material and order, and links this slide to that order in the same transaction."""
    if not connection.in_atomic_block:
        raise RuntimeError("Record the slide within the order transaction.")
    require_cutter(actor)
    _kind(kind, BLOCK_KINDS if block else PART_KINDS)
    if block and block.part_id != part.pk:
        raise ValidationError(BLOCK_NOT_IN_CASE)
    if block and block.withdrawn_at is not None:
        raise ValidationError(
            BLOCK_WITHDRAWN.format(block=block_code(part.designator, block.number))
        )
    if block:
        require_internal(blocks=[block.pk])
        require_available(blocks=[block.pk])
    else:
        require_ordinary_material(part.case_id)
        require_container(part.pk)
        require_available(parts=[part.pk])
    _check_first(part, block, first)
    _keep_room(part.pk, block.pk if block else None, first, 1)
    return _make(actor, part, block, kind, revision, first, 1, timezone.now())[0]


@transaction.atomic
@stages.follow
def cut_slides(*, actor, case_id, cuts, kind, stain=None, stain_seen=None):
    """Cut slides from blocks of one case: `cuts` names each block, the first number the form
    showed for it and how many slides (0 cuts none from that block, whose row is still
    checked), all of one kind and stain. One
    block, or the first slides of every block of a case at once. `stain_seen`, the revision
    sequence the form showed for the stain, is checked under the stain's lock (a form always sends
    it). Returns the slides made."""
    case_id = _pk(case_id, Case, "case")
    cuts = _cuts(cuts)
    kind = _kind(kind, BLOCK_KINDS)
    stain_id = _stain(kind, stain)
    stain_seen = None if stain_seen is None else _number("stain_seen", stain_seen, high=2**31 - 1)
    current, readings = _hold(actor)
    with scope(readings):
        _hold_stains([stain_id])
        block_ids = sorted(cut.block for cut in cuts)
        # The blocks' parts, to lock them with the case. A block never moves to another part
        # (migration 0002), so the parts read here are still theirs under the lock.
        parts_of = dict(
            Block.objects.filter(pk__in=block_ids, part__case_id=case_id).values_list(
                "pk", "part_id"
            )
        )
        if len(parts_of) != len(block_ids):
            if not readable_cases(current).filter(pk=case_id).exists():
                raise ValidationError(NO_CASE)
            raise ValidationError(BLOCK_NOT_IN_CASE)
        _case, parts = _lock_case(current, case_id, sorted(set(parts_of.values())))
        parts = {part.pk: part for part in parts}
        share_lock(Block, block_ids)
        blocks = {
            block.pk: block
            for block in Block.objects.filter(pk__in=block_ids, part__case_id=case_id)
        }
        if len(blocks) != len(block_ids):
            raise ValidationError(BLOCK_NOT_IN_CASE)
        selected = [cut.block for cut in cuts if cut.count]
        require_internal(blocks=selected)
        require_available(blocks=selected)
        for block in blocks.values():
            if block.withdrawn_at is not None:
                part = parts[block.part_id]
                raise ValidationError(
                    BLOCK_WITHDRAWN.format(block=block_code(part.designator, block.number))
                )
        highest = dict(
            Slide.objects.filter(block_id__in=block_ids)
            .values("block_id")
            .annotate(highest=Max("number"))
            .values_list("block_id", "highest")
        )
        for cut in cuts:
            block = blocks[cut.block]
            following = highest.get(block.pk, 0) + 1
            if following != cut.first:
                part = parts[block.part_id]
                source = block_code(part.designator, block.number)
                raise ValidationError(
                    NUMBERS_MOVED.format(
                        source=f"block {source}",
                        next=f"{source}-{following}",
                        shown=f"{source}-{cut.first}",
                    )
                )
        revision = _revision(stain_id, stain_seen)
        now = timezone.now()
        made = []
        for cut in sorted(
            cuts,
            key=lambda item: (
                parts[blocks[item.block].part_id].sequence,
                blocks[item.block].number,
            ),
        ):
            if not cut.count:
                continue
            block = blocks[cut.block]
            _keep_room(block.part_id, block.pk, cut.first, cut.count)
            made += _make(
                current, parts[block.part_id], block, kind, revision, cut.first, cut.count, now
            )
        return made


@transaction.atomic
@stages.follow
def prepare_from_part(*, actor, case_id, part_id, first, count, kind, stain=None, stain_seen=None):
    """Make touch or smear preparations from a part directly, numbered among the part's own
    preparations (A-1, A-2) from `first`, the number the form showed."""
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    first = _number("first", first)
    count = _number("count", count, high=MAX_SLIDES_AT_ONCE)
    kind = _kind(kind, PART_KINDS)
    stain_id = _stain(kind, stain)
    stain_seen = None if stain_seen is None else _number("stain_seen", stain_seen, high=2**31 - 1)
    current, readings = _hold(actor)
    with scope(readings):
        _hold_stains([stain_id])
        _case, parts = _lock_case(current, case_id, [part_id])
        require_ordinary_material(case_id)
        require_container(part_id)
        require_available(parts=[part_id])
        part = parts[0]
        _check_first(part, None, first)
        revision = _revision(stain_id, stain_seen)
        _keep_room(part.pk, None, first, count)
        return _make(current, part, None, kind, revision, first, count, timezone.now())


NOT_TO_CUT_AGAIN = "Slide {slide} is not a rejected slide to be cut again."
ALREADY_CUT_AGAIN = "Slide {slide} was cut again already, as {replacement}."


def replacement_kind(kind, from_block):
    """The kind of a slide cut again in place of a rejected slide of `kind`: a recut from a block
    (an unstained slide stays unstained), the same preparation from a part."""
    if not from_block:
        if kind == SlideKind.RECEIVED:
            raise ValidationError("A received slide needs a source block for a local recut.")
        return kind
    return SlideKind.UNSTAINED if kind == SlideKind.UNSTAINED else SlideKind.RECUT


@transaction.atomic
@stages.follow
def cut_again(*, actor, case_id, slide_id, first, stain=None, stain_seen=None, ordered=None):
    """Cut one slide again in place of a rejected slide to be cut again (histology.checking): from
    the same block, or the same part for a preparation, numbered next (`first`, the number the
    form showed), as a recut (or the same preparation), with the stain given (the form offers the
    rejected slide's). An active order fixes the stain revision. The browser also
    supplies whether the order was active when drawn. Returns the slide made."""
    from further_work import links

    case_id = _pk(case_id, Case, "case")
    slide_id = _pk(slide_id, Slide, "slide")
    first = _number("first", first)
    stain_seen = None if stain_seen is None else _number("stain_seen", stain_seen, high=2**31 - 1)
    current, readings = _hold(actor)
    with scope(readings):
        # The rejected slide's part, block and kind never change (migration 0004): read before
        # the locks to know what to lock, and read again under them.
        source = (
            Slide.objects.filter(pk=slide_id, part__case_id=case_id)
            .values("part_id", "block_id", "kind")
            .first()
        )
        if source is None:
            if not readable_cases(current).filter(pk=case_id).exists():
                raise ValidationError(NO_CASE)
            raise ValidationError(SLIDE_NOT_IN_CASE)
        kind = replacement_kind(source["kind"], source["block_id"] is not None)
        stain_id = _stain(kind, stain)
        _hold_stains([stain_id])
        _case, parts = _lock_case(current, case_id, [source["part_id"]])
        part = parts[0]
        if source["block_id"] is None and gynecology.is_gynecologic(case_id):
            _, methods = gynecology.latest_preparations(case_id)
            if methods.get(part.pk) != kind:
                raise ValidationError("Review the part’s preparation on the case.", code="workflow")
        elif kind in CYTOLOGY_ONLY:
            from cytology.workflow import require_workflow

            require_workflow(part.case_id)
        block = None
        if source["block_id"] is not None:
            share_lock(Block, [source["block_id"]])
            block = Block.objects.get(pk=source["block_id"])
            require_internal(blocks=[block.pk])
            if block.withdrawn_at is not None:
                raise ValidationError(
                    BLOCK_WITHDRAWN.format(block=block_code(part.designator, block.number))
                )
        rejected = Slide.objects.select_for_update().get(pk=slide_id)
        require_available(
            blocks=[block.pk] if block else (),
            parts=() if block else [part.pk],
            slides=[slide_id],
        )
        code = slide_code(part.designator, block.number if block else None, rejected.number)
        if rejected.rejected_at is None or not rejected.to_cut_again:
            raise ValidationError(NOT_TO_CUT_AGAIN.format(slide=code))
        made = Slide.objects.filter(replaces_id=rejected.pk).values_list("number", flat=True)
        made = made.first()
        if made is not None:
            raise ValidationError(
                ALREADY_CUT_AGAIN.format(
                    slide=code,
                    replacement=slide_code(part.designator, block.number if block else None, made),
                )
            )
        _check_first(part, block, first)
        linked, revision = links.pinned_revision(rejected.pk)
        if ordered is not None and ordered is not linked:
            raise ValidationError(ORDER_CHANGED)
        if not linked:
            revision = _revision(stain_id, stain_seen)
        elif revision and (
            stain_id != revision.stain_id or stain_seen not in (None, revision.sequence)
        ):
            raise ValidationError({"stain": ORDER_STAIN})
        replacement = _make(
            current, part, block, kind, revision, first, 1, timezone.now(), replaces=rejected
        )[0]
        links.replaced_locked(actor=current, original=rejected, replacement=replacement)
        return replacement
