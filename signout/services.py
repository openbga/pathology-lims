"""Assigning a case to a pathologist, taking it, and reassigning it.

`assign_case` gives a case to a pathologist; `take_case` is a pathologist giving it to themselves.
A case nobody has is assigned without a reason. A case that has a pathologist is reassigned: the
new assignment replaces the current one and needs a reason (signout.models). Who may do which is
signout.permissions: supervisors and pathologists' assistants assign and reassign; a pathologist
takes a case nobody has, or a colleague's case with a reason.

Each change holds the acting account and the pathologist it names (accounts.acting.hold_actors,
in the order of their gates), checks the actor's role and the pathologist's on those readings,
locks the case, reads the case's current assignment under that lock, decides from that reading
alone, and records the new assignment with an attributed audit event in the same transaction, at
READ COMMITTED. Removing a role or deactivating either account takes their access gates and so
waits for the change under way; a change that starts while such a removal waits queues behind it
and reads the account as it then is. The roles are read once more, held, after the case lock.

A stale page is refused. The form says which assignment it showed (`seen`: the current
assignment's id, or None when the case had none); if the case's current assignment is another one
when the change holds the case lock, nothing is saved and the person is told who has the case
now. Giving a case to the pathologist who has it already is refused as no change.

Which cases. A case is assigned while it is open: Ready for review or a stage before it
(signout.selectors). A case that has gone past review (a later item's stage) is refused.

Lock order (cases.services): the acting account and the named pathologist (as actors are held),
then the case row FOR UPDATE (cases.services.lock_case_parts, with no parts), then the case's
assignment rows by sequence FOR UPDATE. Every change of a case's assignment takes the case row
first, so two people assigning the same case wait for each other and the second reads what the
first saved.

Patient information. Nothing here reads or copies a patient's details. A reason is narrative,
audited as written; its help says not to repeat a patient's name or identifiers.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import has_role, held_roles
from cases.models import Case
from cases.services import CANCELLED, closed_stage, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from core.audit import record_event
from core.concurrency import at_read_committed
from histology.status import READY_FOR_REVIEW
from jobs.locks import hold_group_names

from .models import MAX_REASON, Assignment
from .permissions import ASSIGN_ROLES, is_pathologist
from .selectors import pathologist_label, stages_before_ready

ISOLATION = "Assignments are changed only at READ COMMITTED isolation."
NOT_ALLOWED = "Your role does not permit this action."
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NO_CASE = "Choose a case you may open."
NOT_OPEN = "This case is past review: its pathologist is no longer changed here."
NOT_A_PATHOLOGIST = (
    "Choose an active account that holds the Pathologist role. {person} does not hold it now."
)
NOT_ACTIVE = "Choose an active account that holds the Pathologist role."
INACTIVE = (
    "Choose an active account that holds the Pathologist role. {person}'s account is inactive."
)
YOU_ARE_NOT_A_PATHOLOGIST = "Only an account that holds the Pathologist role takes a case."
REASON_REQUIRED = "Give the reason for reassigning the case."
REASON_NOT_NEEDED = "This case has no pathologist yet: it is assigned without a reason."
REASON_TOO_LONG = f"Keep the reason to {MAX_REASON} characters."
SAME_PATHOLOGIST = "This case is assigned to {person} already. Nothing was changed."
MOVED = (
    "This case's assignment changed after this page was drawn: {state}. Nothing was saved; check "
    "the case and try again."
)


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _pk(value, model, name):
    if hasattr(value, "_meta"):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or isinstance(value, bool) or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _recipient(value):
    """The id of the account a case is to be given to (an account or its id). A value that is not
    one gets the generic refusal the form gives too, so neither tells a malformed value apart."""
    if hasattr(value, "_meta"):
        if not isinstance(value, User) or type(value.pk) is not int:
            raise ValidationError({"pathologist": NOT_ACTIVE})
        value = value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({"pathologist": NOT_ACTIVE})
    return value


def _seen(value):
    """The assignment a page showed: an id, or None when it showed none."""
    if value is None:
        return None
    return _pk(value, Assignment, "seen")


def _reason(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError({"reason": NOT_TEXT})
    value = value.strip()
    if len(value) > MAX_REASON:
        raise ValidationError({"reason": REASON_TOO_LONG})
    return value


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


def state_of(assignment):
    """The case's assignment in words (for a message): who has it, since when, from whom."""
    if assignment is None:
        return "it has no pathologist"
    person = pathologist_label(assignment.pathologist)
    if assignment.taken:
        return f"{person} took it at {_when(assignment.assigned_at)}"
    by = pathologist_label(assignment.assigned_by)
    return f"{by} assigned it to {person} at {_when(assignment.assigned_at)}"


def _audited(assignment):
    return {
        "case": assignment.case_id,
        "sequence": assignment.sequence,
        "pathologist": assignment.pathologist_id,
        "assigned_by": assignment.assigned_by_id,
        "assigned_at": assignment.assigned_at.isoformat(),
        "replaces": assignment.replaces_id,
    }


def _hold(actor, pathologist_id):
    """The acting account and the pathologist held (accounts.acting), the actor first read as
    held. Returns (actor reading, pathologist reading or None, readings)."""
    _read_committed()
    if getattr(actor, "pk", None) is None:
        raise PermissionDenied(NOT_ALLOWED)
    named = [actor]
    if pathologist_id != actor.pk:
        named.append(User(pk=pathologist_id))
    readings = {reading.pk: reading for reading in hold_actors(named)}
    current = readings.get(actor.pk)
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    return current, readings.get(pathologist_id), list(readings.values())


def _check_pathologist(reading, actor=None):
    """The named account may be given cases, from its reading as held: active staff holding the
    Pathologist role itself (its memberships held FOR KEY SHARE by hold_actors, so this reading
    stands until the change commits).

    A refusal names the account only when the assignment pages show it already: it holds the
    Pathologist role now (the Assign picker offers it while it is active), or it is the
    pathologist of an assignment of a case the actor may read (a stored fact: it was offered and
    chosen before). Any other id (staff who never were pathologists, active or not, a client
    portal account, an id that names no account) gets one generic refusal, the same as the form
    gives a value it cannot read, so the answer tells none of them apart. The service decides this
    alone, from its own reading under its locks; nothing the caller passes takes part."""
    if reading is None or reading.client_id is not None:
        raise ValidationError({"pathologist": NOT_ACTIVE})
    holds_role = is_pathologist(hold_group_names(reading.pk, mode="key share"))
    if reading.is_active and holds_role:
        return
    shown = holds_role or _named_in_assignment(reading.pk, actor)
    if not shown:
        raise ValidationError({"pathologist": NOT_ACTIVE})
    person = pathologist_label(reading)
    if not reading.is_active:
        raise ValidationError({"pathologist": INACTIVE.format(person=person)})
    raise ValidationError({"pathologist": NOT_A_PATHOLOGIST.format(person=person)})


def _named_in_assignment(account_id, actor):
    """Whether account `account_id` is the pathologist of an assignment of a case `actor` may
    read (every case, for staff; none without an actor)."""
    from cases.selectors import readable_cases

    if actor is None:
        return False
    try:
        cases = readable_cases(actor)
    except PermissionDenied:
        return False
    return Assignment.objects.filter(pathologist_id=account_id, case_id__in=cases).exists()


def _change(*, current, pathologist, case_id, seen, reason, readings, taking):
    with scope(readings):
        try:
            case, _parts = lock_case_parts(actor=current, case_id=case_id, part_ids=[])
        except ValidationError as exc:
            # A closed case (cases.services.refuse_closed), keyed on its stage: a cancelled one is
            # said cancelled, any other is past review.
            stage = closed_stage(exc)
            if stage == CANCELLED_STAGE:
                raise ValidationError(CANCELLED) from exc
            if stage is not None:
                raise ValidationError(NOT_OPEN) from exc
            raise ValidationError(NO_CASE) from exc
        # The roles once more, read and held after the case lock: what the decision rests on.
        roles = held_roles(current, mode="key share")
        if taking:
            if not is_pathologist(hold_group_names(current.pk, mode="key share")):
                raise PermissionDenied(YOU_ARE_NOT_A_PATHOLOGIST)
        elif not roles.intersection(ASSIGN_ROLES):
            raise PermissionDenied(NOT_ALLOWED)
        _check_pathologist(pathologist, current)
        # The status lock_case_parts read after the case lock: every change of a case's slides
        # takes that lock first, so it is what is committed.
        if case.status not in (*stages_before_ready(), READY_FOR_REVIEW):
            raise ValidationError(NOT_OPEN)
        chain = list(
            Assignment.objects.filter(case_id=case.pk)
            .select_related("pathologist", "assigned_by")
            .order_by("sequence")
            .select_for_update(of=("self",))
        )
        now_current = chain[-1] if chain else None
        if (now_current.pk if now_current else None) != seen:
            raise ValidationError(MOVED.format(state=state_of(now_current)), code="moved")
        if now_current is not None and now_current.pathologist_id == pathologist.pk:
            raise ValidationError(
                SAME_PATHOLOGIST.format(person=pathologist_label(now_current.pathologist))
            )
        if now_current is None and reason:
            raise ValidationError({"reason": REASON_NOT_NEEDED})
        if now_current is not None and not reason:
            raise ValidationError({"reason": REASON_REQUIRED})
        made = Assignment.objects.create(
            case_id=case.pk,
            sequence=(now_current.sequence + 1) if now_current else 1,
            pathologist=pathologist,
            assigned_by=current,
            assigned_at=timezone.now(),
            replaces=now_current,
            reason=reason,
        )
        # Named by what happened, as the case's history words it: the pathologist who gave the case
        # to themselves took it, whichever page they used.
        took = pathologist.pk == current.pk
        if now_current is None:
            action = "case.taken" if took else "case.assigned"
        else:
            action = "case.taken_over" if took else "case.reassigned"
        record_event(
            actor=current,
            action=action,
            obj=made,
            before=_audited(now_current) if now_current else None,
            after=_audited(made),
            reason=reason,
        )
        return made


@transaction.atomic
def assign_case(*, actor, case_id, pathologist, seen, reason=""):
    """Assign case `case_id` to `pathologist` (an account or its id), or reassign it with a
    reason. `seen` is the id of the case's current assignment the page showed (None: it showed
    none). Returns the new Assignment."""
    case_id = _pk(case_id, Case, "case")
    pathologist_id = _recipient(pathologist)
    seen = _seen(seen)
    reason = _reason(reason)
    current, named, readings = _hold(actor, pathologist_id)
    if not has_role(current, *ASSIGN_ROLES):
        raise PermissionDenied(NOT_ALLOWED)
    return _change(
        current=current,
        pathologist=named,
        case_id=case_id,
        seen=seen,
        reason=reason,
        readings=readings,
        taking=False,
    )


@transaction.atomic
def take_case(*, actor, case_id, seen, reason=""):
    """The acting pathologist takes case `case_id`: one nobody has, or, with a reason, one
    assigned to a colleague. `seen` as for assign_case. Returns the new Assignment."""
    case_id = _pk(case_id, Case, "case")
    seen = _seen(seen)
    reason = _reason(reason)
    current, named, readings = _hold(actor, getattr(actor, "pk", None))
    return _change(
        current=current,
        pathologist=named,
        case_id=case_id,
        seen=seen,
        reason=reason,
        readings=readings,
        taking=True,
    )
