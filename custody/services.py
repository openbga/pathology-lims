"""Catalog maintenance and explicit, one-item handovers.

Hold all named accounts, then catalog rows FOR SHARE by id, then the case, its parts,
block and slide in cases.services order. Case writers serialize on the case. Catalog
editors take a single location FOR UPDATE and never wait for a case.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor, hold_actors
from accounts.models import User
from accounts.roles import ROLES, has_role
from cases.models import Case
from cases.services import lock_case_parts
from catalog.services import normalise_code
from consultations import return_guards
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from jobs.locks import share_lock
from referrals import guards
from requisitions.status import require_material

from . import events, evidence, material
from .models import Action, CustodyEvent, Location, LocationKind, LocationRevision
from .permissions import require_handover, require_manager

CREATED = "custody.location_created"
UPDATED = "custody.location_updated"
DESTINATION = "Choose an active destination."
RECEIVER = "Choose an active member of the laboratory staff."


def _writable():
    if not at_read_committed():
        raise ValidationError("Custody changes require READ COMMITTED isolation.")


def _manager(actor):
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_manager(current)
    return current


def _text(name, value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({name: "Give valid text."})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({name: "Give valid text."}) from None
    return value.strip()


def _reason(value):
    value = _text("reason", value)
    if not value or len(value) > 1000:
        raise ValidationError({"reason": "Give a reason of up to 1,000 characters."})
    return value


def _save(location, current, *, before=None, reason=""):
    if type(location.is_active) is not bool:
        raise ValidationError({"is_active": "Choose whether the location is active."})
    if location.kind not in LocationKind.values:
        raise ValidationError({"kind": "Choose a location type."})
    location.name = _text("name", location.name)
    location.full_clean()
    if before is not None:
        if before == snapshot(location):
            raise ValidationError("Change at least one detail before saving.")
        outside_before = before["kind"] == LocationKind.EXTERNAL
        outside_after = location.kind == LocationKind.EXTERNAL
        if (
            outside_before != outside_after
            and CustodyEvent.objects.filter(destination__location=location).exists()
        ):
            raise ValidationError(
                {
                    "kind": (
                        "This location has a custody history. Create a new location to change "
                        "whether it is inside or outside the laboratory."
                    )
                }
            )
        before["revision"] = location.revision
        location.revision += 1
    try:
        with transaction.atomic():
            location.save()
    except IntegrityError as exc:
        # A competing save can claim the same code or name after validation.
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "custody_active_name":
            raise ValidationError(
                {"name": "Another active location already has this name."}
            ) from exc
        if constraint == "custody_location_code_key":
            raise ValidationError({"code": "Another location already uses this code."}) from exc
        raise
    record_event(
        actor=current,
        action=UPDATED if before else CREATED,
        obj=location,
        before=before,
        after=snapshot(location) | {"revision": location.revision},
        reason=reason,
    )
    return location


@transaction.atomic
def create_location(*, actor, code, name, kind, is_active=True):
    current = _manager(actor)
    location = Location(
        code=normalise_code(_text("code", code)),
        name=name,
        kind=kind,
        is_active=is_active,
    )
    return _save(location, current)


@transaction.atomic
def update_location(*, actor, location_id, expected_revision, name, kind, is_active, reason):
    current = _manager(actor)
    if not material.valid_id(location_id):
        raise ValidationError("Choose a location.")
    location = Location.objects.select_for_update().filter(pk=location_id).first()
    if not location or type(expected_revision) is not int or expected_revision != location.revision:
        raise ValidationError("The location changed. Review it before saving again.")
    before = snapshot(location)
    location.name, location.kind, location.is_active = name, kind, is_active
    return _save(location, current, before=before, reason=_reason(reason))


def _actors(actor, kind, receiver_id, retained_handler):
    ids = {actor.pk}
    if receiver_id is not None:
        if not material.valid_id(receiver_id):
            raise ValidationError({"receiver_id": RECEIVER})
        ids.add(receiver_id)
    elif retained_handler is not None:
        # A correction may preserve the historical handler, even an inactive one.
        ids.add(retained_handler)
    held = {user.pk: user for user in hold_actors([User(pk=pk) for pk in ids])}
    current = held.get(actor.pk)
    if current is None:
        raise PermissionDenied
    require_handover(current, kind)
    if receiver_id is not None and (
        receiver_id not in held or not has_role(held[receiver_id], *ROLES)
    ):
        raise ValidationError({"receiver_id": RECEIVER})
    return current


def _retry(current, claim, destination_id, receiver_id, correction, reason):
    saved = (
        CustodyEvent.objects.filter(submission_id=claim.submission, actor=current)
        .select_related("destination")
        .first()
    )
    if not saved:
        return None
    chosen = (
        saved.handler_id
        if saved.handler_specified
        else (saved.received_by_id if saved.action == Action.HANDED else None)
    )
    if (
        (saved.destination and saved.destination.location_id) != destination_id
        or chosen != receiver_id
        or correction != (saved.action == Action.CORRECTED)
        or reason != saved.reason
    ):
        raise ValidationError(evidence.INVALID)
    return saved


def _parties(actor_id, seen, destination, receiver_id, correction):
    """Known parties only. An operator never signs on behalf of somebody outside."""
    if correction:
        handler = receiver_id or seen.handler_id
        if not seen.previous_id:
            raise ValidationError(evidence.STALE)
        if (
            handler == seen.handler_id
            and (destination and destination.location_id) == seen.location_id
        ):
            raise ValidationError(
                "Change the location or the handler before recording a correction."
            )
        return dict(
            action=Action.CORRECTED, handler_id=handler, handler_specified=bool(receiver_id)
        )

    same = destination.location_id == seen.location_id
    sending = destination.kind == LocationKind.EXTERNAL
    returning = seen.kind == LocationKind.EXTERNAL
    if receiver_id is not None:
        if sending or returning:
            raise ValidationError(
                {"receiver_id": "Leave the receiver blank for outside transfers."}
            )
        if receiver_id == actor_id:
            raise ValidationError(
                {"receiver_id": "Choose another staff member or leave this blank."}
            )
        return dict(
            action=Action.HANDED,
            handler_id=receiver_id,
            relinquished_by_id=actor_id,
            received_by_id=receiver_id,
        )
    if same:
        if sending:
            raise ValidationError("Choose a different destination.")
        raise ValidationError("Choose another location or a different staff member to receive it.")
    if sending:
        return dict(action=Action.SENT, handler_id=actor_id, relinquished_by_id=actor_id)
    if returning:
        return dict(action=Action.RETURNED, handler_id=actor_id, received_by_id=actor_id)
    return dict(action=Action.MOVED if seen.location_id else Action.PLACED, handler_id=actor_id)


@sensitive_variables()
@transaction.atomic
def handover(
    *,
    actor,
    case_id,
    kind,
    item_id,
    token,
    destination_id,
    receiver_id=None,
    correction=False,
    reason="",
):
    """Append handling or a reasoned correction to the handling the operator saw."""
    _writable()
    if not material.valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    require_handover(actor, kind)
    if not material.valid_id(case_id) or not material.valid_id(item_id):
        raise Case.DoesNotExist
    if type(correction) is not bool:
        raise ValidationError(evidence.INVALID)
    claim = evidence.read(actor, case_id, kind, item_id, correction, token)
    current = _actors(actor, kind, receiver_id, claim.handler_id if correction else None)
    if correction:
        reason = _reason(reason)
    elif reason != "":
        raise ValidationError(evidence.INVALID)
    if not material.valid_id(destination_id) and not (correction and destination_id is None):
        raise ValidationError({"destination_id": DESTINATION})

    share_lock(Location, [claim.source_id, destination_id])
    lock_case_parts(actor=current, case_id=case_id, clinical=True)
    case = material.case_key(current, case_id)
    record = material.one_item(case, kind, item_id, lock=True)
    # A hold permits handling. A rejection ends it for the part and every descendant.
    require_material(case_id, [record.part_id])
    if record.status or record.revisions != claim.material:
        raise ValidationError(evidence.STALE)
    prior = _retry(current, claim, destination_id, receiver_id, correction, reason)
    if prior:
        return prior
    if record.received and destination_id is None:
        raise ValidationError({"destination_id": "Keep a known location for a received item."})
    seen = events.position(case_id, kind, item_id)
    places = evidence.offered(internal=record.received)
    if (
        claim.previous_id != seen.previous_id
        or claim.source_id != seen.location_id
        or claim.source_revision != seen.revision
        or claim.locations != evidence.options(places)
    ):
        raise ValidationError(evidence.STALE)
    if seen.previous_id:
        out, resolved, returned, restored = (
            return_guards.custody_heads(guards.custody_heads(CustodyEvent.objects))
            .values_list("out", "resolved", "returned", "restored")
            .get(pk=seen.previous_id)
        )
        if out:
            raise ValidationError(guards.RETURN_FIRST, code="out")
        if correction and resolved:
            raise ValidationError("A recorded send-out return or void cannot be corrected.")
        if returned:
            raise ValidationError(return_guards.UNAVAILABLE)
        if correction and restored:
            raise ValidationError("A voided consultation return cannot be corrected here.")
    destination = None
    if correction and destination_id is not None and destination_id == seen.location_id:
        # The source is locked and still at the signed revision, even if retired.
        destination = LocationRevision.objects.get(pk=seen.source_id)
    elif destination_id is not None:
        chosen = next((place for place in places if place.pk == destination_id), None)
        if not chosen:
            raise ValidationError({"destination_id": DESTINATION})
        destination = LocationRevision.objects.get(location=chosen, revision=chosen.revision)
    parties = _parties(current.pk, seen, destination, receiver_id, correction)
    return events.append(
        actor=current,
        case_id=case_id,
        kind=kind,
        item_id=item_id,
        seen=seen,
        destination_id=destination and destination.pk,
        submission_id=claim.submission,
        reason=reason,
        **parties,
    )
