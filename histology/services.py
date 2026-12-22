"""Grossing a specimen part, adding blocks to it later, correcting its gross description,
withdrawing a block and adding gross photographs. Each change holds the acting account, checks its
role on that reading, locks what it decides from, and records an attributed audit event in the
same transaction. Each refuses to run at an isolation stricter than READ COMMITTED, where a read
under a lock would come from a snapshot older than the lock.

Lock order: the one cases.services writes for every app working on a case, of which these
changes take:

1. the acting account (accounts.acting.hold_actors);
2. the case row FOR UPDATE, then its parts in letter order (cases.services.lock_case_parts): every
   change here adds to or changes what belongs to a part of the case, so two changes of one
   case's blocks queue on the case row and the second reads what the first committed;
3. the grossing records of those parts, which go with their part (by the part's letter);
4. blocks by id.

Block numbers. A part's next block number is one more than its highest, read under the case lock
that every addition of a block takes, so two people adding blocks to one part at once get A3 and
A4, never two A3s; a rolled-back addition gave nothing. Blocks are never deleted (migration 0002),
so a number is never given twice. The form that adds blocks shows the numbers they will take and
sends the first back (`first_number`): when someone added blocks meanwhile the numbers are no
longer those the person wrote on the cassettes, and the change is refused, not renumbered.

The right record. Every change names the case, and the part or block within it; a part or block
of another case is refused before anything is changed, and so is a withdrawn block.

A closed case. A case at a closed stage (Signed out) takes no more work: the case lock
(cases.services.lock_case_parts) refuses it, with CLOSED, for every change here.

Patient information. Nothing here reads or copies a marked field. The gross description, the
notes and reasons are narrative, audited as written; their help says not to repeat a patient's
details there. Photographs are stored under a neutral name (the part's letter), never the name
the file was chosen under.
"""

from dataclasses import replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Model
from django.utils import timezone

from accounts.acting import hold_actors, scope
from attachments.services import attach
from cases import stages
from cases.days import laboratory_zone
from cases.models import Case, Part
from cases.services import lock_case_parts
from consultations.material import require_container
from consultations.return_guards import require_available
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from cytology import gynecology
from referrals.guards import require_internal
from requisitions.status import require_material

from .models import Block, Grossing, Submission, block_code
from .permissions import require_grosser
from .usage import blocks_in_use

# The most blocks one change adds: a large resection submitted entirely fits; a part may have more,
# added in several changes.
MAX_BLOCKS_AT_ONCE = 200
MAX_BLOCK_NUMBER = 32767

ISOLATION = "Grossing records are changed only at READ COMMITTED isolation."
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NOT_A_FLAG = "Give yes or no."
NOT_A_NUMBER = "Give a whole number."
NOT_ALLOWED = "Your role does not permit this action."
NO_CASE = "This case is not available."
PART_NOT_IN_CASE = "This part is not in this case."
BLOCK_NOT_IN_CASE = "This block is not in this case."
ALREADY_GROSSED = (
    "Part {part} was grossed by {person} at {at} meanwhile. Your typing is kept below."
)
NOT_GROSSED = "Part {part} has not been grossed yet. Gross it first."
DESCRIPTION_REQUIRED = "Write the gross description."
SUBMISSION_NOT_OFFERED = "Choose how the part was submitted from the list."
BLOCKS_REQUIRED = "Record the blocks submitted, at least one."
NO_BLOCKS_WHEN_NOT_SUBMITTED = (
    "A part that was not submitted has no blocks. Remove the blocks or choose how it was submitted."
)
NOTE_REQUIRED = "Say what the block holds."
NOTE_TOO_LONG = "Keep the note to 200 characters."
TOO_MANY_BLOCKS = f"Record at most {MAX_BLOCKS_AT_ONCE} blocks at a time."
NUMBERS_FULL = f"A part has at most {MAX_BLOCK_NUMBER} blocks."
NOT_SUBMITTED = (
    "Part {part} was recorded as not submitted. Correct its gross description before adding blocks."
)
NUMBERS_MOVED = (
    "Blocks were added to part {part} meanwhile: its next block is now {next}, not {shown}. "
    "Check the numbers written on your cassettes; your notes are kept below."
)
STALE = "This record was changed by someone else meanwhile. Reopen it to see the change."
PROCEDURE_CHANGED = "The procedure for this part changed while this form was open."
PROCEDURE_CHANGED_CODE = "procedure_changed"
REVIEW_PROCEDURE = (
    "Your entries were kept. Review the current procedure and gross description, including any "
    "inserted wording, before saving again."
)
REASON_REQUIRED = "Give the reason."
NO_CHANGE = "Nothing was changed."
HAS_BLOCKS = "Part {part} has blocks. Withdraw them before recording it as not submitted."
ALREADY_WITHDRAWN = "Block {block} was withdrawn already."
BLOCK_IN_USE = "Block {block} has slides cut from it and cannot be withdrawn."
NO_FILES = "Choose at least one file."
DIRECT_ONLY = "Record direct slides on the gynecologic cytology case."

GROSSING_TEXT = ("description", "inking", "decalcification")
GROSSING_FIELDS = ("description", "submission", "tissue_kept", "inking", "decalcification")


# --- Boundaries ---------------------------------------------------------------------------------


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _pk(value, model, name):
    """A record's id, given as a saved instance of `model` or as its id (a real integer)."""
    if isinstance(value, Model):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _text(name, value, *, required=False, message=None):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError({name: NOT_TEXT})
    value = value.strip()
    if required and not value:
        raise ValidationError({name: message or DESCRIPTION_REQUIRED})
    return value


def _flag(name, value):
    if type(value) is not bool:
        raise ValidationError({name: NOT_A_FLAG})
    return value


def _number(name, value):
    if type(value) is not int:
        raise ValidationError({name: NOT_A_NUMBER})
    return value


def _submission(value):
    if not isinstance(value, str) or value not in Submission.values:
        raise ValidationError({"submission": SUBMISSION_NOT_OFFERED})
    return value


def _notes(notes, *, field="blocks"):
    """The blocks' notes, read once, each stripped and required."""
    if notes is None:
        return []
    if isinstance(notes, (str, bytes)):
        raise ValidationError({field: NOT_TEXT})
    try:
        given = list(notes)
    except TypeError as exc:
        raise ValidationError({field: NOT_TEXT}) from exc
    if len(given) > MAX_BLOCKS_AT_ONCE:
        raise ValidationError({field: TOO_MANY_BLOCKS})
    cleaned = []
    for note in given:
        if not isinstance(note, str) or "\0" in note:
            raise ValidationError({field: NOT_TEXT})
        note = note.strip()
        if not note:
            raise ValidationError({field: NOTE_REQUIRED})
        if len(note) > 200:
            raise ValidationError({field: NOTE_TOO_LONG})
        cleaned.append(note)
    return cleaned


def _grossing_text(details):
    for name in GROSSING_TEXT:
        if len(details[name]) > Grossing._meta.get_field(name).max_length:
            raise ValidationError(
                {name: f"Keep this to {Grossing._meta.get_field(name).max_length} characters."}
            )


def _person(user):
    return " ".join(part for part in (user.first_name, user.last_name) if part) or user.username


# --- Locks --------------------------------------------------------------------------------------


def _hold(actor):
    """Hold the acting account and check its role on that reading."""
    _read_committed()
    readings = hold_actors([actor]) if getattr(actor, "pk", None) else []
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    require_grosser(current)
    return current, readings


def require_ordinary_material(case_id):
    """A new gynecologic case takes only the direct slides specified in its history."""
    if gynecology.is_gynecologic(case_id):
        raise ValidationError(DIRECT_ONLY, code="workflow")


def _lock_part(current, case_id, part_id, *, grossing=False):
    """Lock the case and the one part, refusing a part of another case."""
    try:
        case, parts = lock_case_parts(actor=current, case_id=case_id, part_ids=[part_id])
    except Case.DoesNotExist as exc:
        raise ValidationError(NO_CASE) from exc
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError(PART_NOT_IN_CASE) from exc
        if "case" in errors:  # a case that does not exist or the actor may not read
            raise ValidationError(NO_CASE) from exc
        raise
    require_material(case.pk, [part_id], grossing=grossing)
    if grossing:
        require_ordinary_material(case.pk)
        require_container(part_id)
        require_available(parts=[part_id])
    return case, parts[0]


def _locked_grossing(part):
    return Grossing.objects.select_for_update().filter(part_id=part.pk).first()


def _check_procedure(part, expected_procedure_id):
    """Check the editor's procedure under the case and part locks."""
    if expected_procedure_id is None:
        return
    expected = _number("expected_procedure_id", expected_procedure_id)
    current = Part.objects.values_list("procedure_id", flat=True).get(pk=part.pk)
    # Zero is the editor’s explicit claim that the part had no procedure.
    if (current or 0) != expected:
        raise ValidationError(
            f"{PROCEDURE_CHANGED} {REVIEW_PROCEDURE}", code=PROCEDURE_CHANGED_CODE
        )


def _next_number(part):
    """The part's next block number, read under the case lock every block addition takes."""
    highest = Block.objects.filter(part_id=part.pk).aggregate(highest=Max("number"))["highest"]
    return (highest or 0) + 1


def _check_first(part, first_number):
    following = _next_number(part)
    if following != first_number:
        raise ValidationError(
            NUMBERS_MOVED.format(
                part=part.designator,
                next=block_code(part.designator, following),
                shown=block_code(part.designator, first_number),
            ),
            code="blocks_changed",
        )
    return following


def _check_submission(part, submission, *, new_blocks=None):
    """A prior cell block can account for a submission, but never for gross-only work."""
    if submission != Submission.NONE and new_blocks is not False:
        return
    active = Block.objects.filter(
        part_id=part.pk, received=False, withdrawn_at__isnull=True
    ).exists()
    if submission == Submission.NONE and active:
        raise ValidationError({"submission": HAS_BLOCKS.format(part=part.designator)})
    if submission != Submission.NONE and not active:
        raise ValidationError({"blocks": BLOCKS_REQUIRED})


# --- Audit --------------------------------------------------------------------------------------


def _audited_grossing(grossing):
    state = snapshot(grossing)
    state["part"] = grossing.part_id
    state["grossed_at"] = grossing.grossed_at.isoformat()
    state["grossed_by"] = grossing.grossed_by_id
    return state


def _audited_block(block, designator):
    state = snapshot(block)
    state.update(
        part=block.part_id,
        number=block.number,
        block=block_code(designator, block.number),
        created_at=block.created_at.isoformat(),
        created_by=block.created_by_id,
        withdrawn_at=block.withdrawn_at.isoformat() if block.withdrawn_at else None,
        withdrawn_by=block.withdrawn_by_id,
        withdrawn_reason=block.withdrawn_reason,
    )
    return state


def _create_blocks(current, part, notes, first, now):
    if first + len(notes) - 1 > MAX_BLOCK_NUMBER:
        raise ValidationError({"blocks": NUMBERS_FULL})
    blocks = []
    for offset, note in enumerate(notes):
        block = Block.objects.create(
            part_id=part.pk,
            number=first + offset,
            content_note=note,
            created_at=now,
            created_by=current,
        )
        record_event(
            actor=current,
            action="block.created",
            obj=block,
            after=_audited_block(block, part.designator),
        )
        blocks.append(block)
    return blocks


# --- Changes ------------------------------------------------------------------------------------


@transaction.atomic
@stages.follow
def gross_part(
    *,
    actor,
    case_id,
    part_id,
    description,
    submission,
    tissue_kept,
    inking="",
    decalcification="",
    blocks=(),
    expected_procedure_id=None,
    first_number=1,
):
    """Record the grossing of a part with the blocks submitted from it (`blocks`: what each holds,
    in order, starting at the next number after any cell blocks). Refused when the part was grossed
    already or the procedure the editor showed has changed. Returns the grossing record and its
    blocks."""
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    first_number = _number("first_number", first_number)
    details = {
        "description": _text("description", description, required=True),
        "submission": _submission(submission),
        "tissue_kept": _flag("tissue_kept", tissue_kept),
        "inking": _text("inking", inking),
        "decalcification": _text("decalcification", decalcification),
    }
    _grossing_text(details)
    notes = _notes(blocks)
    if details["submission"] == Submission.NONE and notes:
        raise ValidationError({"blocks": NO_BLOCKS_WHEN_NOT_SUBMITTED})
    current, readings = _hold(actor)
    with scope(readings):
        _case, part = _lock_part(current, case_id, part_id, grossing=True)
        _check_procedure(part, expected_procedure_id)
        existing = _locked_grossing(part)
        if existing is not None:
            raise ValidationError(
                ALREADY_GROSSED.format(
                    part=part.designator,
                    person=_person(existing.grossed_by),
                    at=timezone.localtime(existing.grossed_at, laboratory_zone()).strftime(
                        "%Y-%m-%d %H:%M %Z"
                    ),
                )
            )
        _check_submission(part, details["submission"], new_blocks=bool(notes))
        first = _check_first(part, first_number)
        now = timezone.now()
        grossing = Grossing.objects.create(
            part_id=part.pk, grossed_at=now, grossed_by=current, **details
        )
        record_event(
            actor=current,
            action="grossing.recorded",
            obj=grossing,
            after=_audited_grossing(grossing),
        )
        made = _create_blocks(current, part, notes, first, now)
        return grossing, made


@transaction.atomic
@stages.follow
def add_blocks(*, actor, case_id, part_id, first_number, blocks):
    """Add blocks to a part grossed earlier. `first_number` is the number the form showed for the
    first of them: when it is no longer the part's next, the change is refused."""
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    first_number = _number("first_number", first_number)
    notes = _notes(blocks)
    if not notes:
        raise ValidationError({"blocks": BLOCKS_REQUIRED})
    current, readings = _hold(actor)
    with scope(readings):
        _case, part = _lock_part(current, case_id, part_id, grossing=True)
        grossing = _locked_grossing(part)
        if grossing is None:
            raise ValidationError(NOT_GROSSED.format(part=part.designator))
        if grossing.submission == Submission.NONE:
            raise ValidationError(NOT_SUBMITTED.format(part=part.designator))
        following = _check_first(part, first_number)
        return _create_blocks(current, part, notes, following, timezone.now())


@transaction.atomic
def correct_grossing(
    *, actor, case_id, part_id, expected_revision, reason, expected_procedure_id=None, **changes
):
    """Correct a part's grossing record (GROSSING_FIELDS) with a reason. Who grossed it and when
    stay as they were. Refused when the procedure the editor showed has changed."""
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    expected_revision = _number("expected_revision", expected_revision)
    reason = _text("reason", reason, required=True, message=REASON_REQUIRED)
    if len(reason) > 1000:
        raise ValidationError({"reason": "Keep the reason to 1000 characters."})
    if unknown := set(changes) - set(GROSSING_FIELDS):
        raise ValidationError(f"Unknown grossing details: {', '.join(sorted(unknown))}.")
    if set(changes) != set(GROSSING_FIELDS):
        raise ValidationError("Give every detail of the grossing record.")
    details = {
        "description": _text("description", changes["description"], required=True),
        "submission": _submission(changes["submission"]),
        "tissue_kept": _flag("tissue_kept", changes["tissue_kept"]),
        "inking": _text("inking", changes["inking"]),
        "decalcification": _text("decalcification", changes["decalcification"]),
    }
    _grossing_text(details)
    current, readings = _hold(actor)
    with scope(readings):
        _case, part = _lock_part(current, case_id, part_id)
        _check_procedure(part, expected_procedure_id)
        grossing = _locked_grossing(part)
        if grossing is None:
            raise ValidationError(NOT_GROSSED.format(part=part.designator))
        if grossing.revision != expected_revision:
            raise ValidationError(STALE)
        if all(getattr(grossing, name) == value for name, value in details.items()):
            raise ValidationError(NO_CHANGE)
        _check_submission(part, details["submission"])
        before = _audited_grossing(grossing)
        for name, value in details.items():
            setattr(grossing, name, value)
        grossing.revision += 1
        grossing.save(update_fields=[*GROSSING_FIELDS, "revision"])
        record_event(
            actor=current,
            action="grossing.corrected",
            obj=grossing,
            before=before,
            after=_audited_grossing(grossing),
            reason=reason,
        )
        return grossing


@transaction.atomic
@stages.follow
def withdraw_block(*, actor, case_id, block_id, expected_revision, reason):
    """Withdraw a block that should not have been made, with a reason, while nothing has been made
    from it. It keeps its number, which is never given again."""
    case_id = _pk(case_id, Case, "case")
    block_id = _pk(block_id, Block, "block")
    expected_revision = _number("expected_revision", expected_revision)
    reason = _text("reason", reason, required=True, message=REASON_REQUIRED)
    if len(reason) > 1000:
        raise ValidationError({"reason": "Keep the reason to 1000 characters."})
    current, readings = _hold(actor)
    with scope(readings):
        part_id = Block.objects.filter(pk=block_id, part__case_id=case_id).values_list(
            "part_id", flat=True
        )
        part_id = part_id.first()
        if part_id is None:
            raise ValidationError(BLOCK_NOT_IN_CASE)
        _case, part = _lock_part(current, case_id, part_id)
        # Under the case lock: a block never moves to another part (migration 0002), so the part
        # read before the lock is still its part; read the block itself again under its lock.
        block = Block.objects.select_for_update().filter(pk=block_id, part_id=part.pk).first()
        if block is None:
            raise ValidationError(BLOCK_NOT_IN_CASE)
        code = block_code(part.designator, block.number)
        if block.revision != expected_revision:
            raise ValidationError(STALE)
        if block.is_withdrawn:
            raise ValidationError(ALREADY_WITHDRAWN.format(block=code))
        if block.received:
            require_available(blocks=[block.pk])
        if block.pk in blocks_in_use([block.pk]):
            # A send-out alone can keep an uncut block in use.
            require_internal(blocks=[block.pk])
            raise ValidationError(BLOCK_IN_USE.format(block=code))
        before = _audited_block(block, part.designator)
        block.withdrawn_at = timezone.now()
        block.withdrawn_by = current
        block.withdrawn_reason = reason
        block.revision += 1
        block.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawn_reason", "revision"])
        record_event(
            actor=current,
            action="block.withdrawn",
            obj=block,
            before=before,
            after=_audited_block(block, part.designator),
            reason=reason,
        )
        return block


@transaction.atomic
def add_photographs(*, actor, case_id, part_id, files):
    """Add gross photographs (attachments.inspection files) to a grossed part, each stored under a
    neutral name: the part's letter, never the name the file was chosen under."""
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    files = list(files or ())
    if not files:
        raise ValidationError({"files": NO_FILES})
    current, readings = _hold(actor)
    with scope(readings):
        _case, part = _lock_part(current, case_id, part_id)
        grossing = Grossing.objects.select_for_update().filter(part_id=part.pk).first()
        if grossing is None:
            raise ValidationError(NOT_GROSSED.format(part=part.designator))
        return attach(
            actor=current,
            owner=grossing,
            files=[
                replace(item, name=f"gross-{part.designator}.{item.extension}") for item in files
            ],
        )
