"""Referral laboratories and the outside places reviewed for them.

Writers hold the account, existing laboratory rows, then all custody locations by id.
A place can change independently. Never treat a later revision as the one reviewed.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, OuterRef, Subquery
from django.utils.text import normalize_newlines

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import require_staff
from catalog.services import normalise_code
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from custody.material import valid_id
from custody.models import Location, LocationKind, LocationRevision
from jobs.locks import share_lock

from .models import Laboratory, LaboratoryRevision
from .permissions import require_laboratory_manager

CREATED = "referrals.laboratory_created"
UPDATED = "referrals.laboratory_updated"
STALE = "The referral laboratory or location changed. Review the current details."
OUTSIDE = "Choose an active location outside the laboratory."


def _reader(user):
    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    current = User.objects.only("is_active", "client_id").filter(pk=user.pk).first()
    if current is None:
        raise PermissionDenied
    require_staff(current)
    return current


def laboratories(user):
    """Staff can still find a retired laboratory and review its last outside identity."""
    _reader(user)
    current = LocationRevision.objects.filter(
        location_id=OuterRef("location_id"), revision=OuterRef("location__revision")
    )
    return Laboratory.objects.select_related("location", "location_revision").annotate(
        current_location_revision_id=Subquery(current.values("pk"))
    )


def external_locations(user):
    """New registrations take a place that has no permanent laboratory code yet."""
    require_laboratory_manager(_reader(user))
    return LocationRevision.objects.filter(
        location__referral_laboratory__isnull=True,
        revision=F("location__revision"),
        is_active=True,
        kind=LocationKind.EXTERNAL,
    ).order_by("name", "code")


def offered(user):
    """A custody edit, even retirement and restoration, needs a fresh review."""
    _reader(user)
    return (
        LaboratoryRevision.objects.filter(
            revision=F("laboratory__revision"),
            is_active=True,
            laboratory__is_active=True,
            location_revision_id=F("laboratory__location_revision_id"),
            location_revision__revision=F("laboratory__location__revision"),
            laboratory__location__is_active=True,
            laboratory__location__kind=LocationKind.EXTERNAL,
        )
        .select_related("laboratory", "location_revision")
        .order_by("name", "code")
    )


def _writable():
    if not at_read_committed():
        raise ValidationError("Referral laboratory changes require READ COMMITTED isolation.")


def hold_revisions(user, revision_ids, *, location_ids=()):
    """After holding the authorized actor, before the case. Pass all other custody keys
    needed by the same change so that every location is locked in a single order.
    """
    _writable()
    choices = offered(user)
    if (
        not isinstance(revision_ids, (tuple, list))
        or not revision_ids
        or not all(map(valid_id, revision_ids))
        or len(set(revision_ids)) != len(revision_ids)
    ):
        raise ValidationError(STALE)
    other = [pk for pk in location_ids if pk is not None]
    if not all(map(valid_id, other)):
        raise ValidationError(STALE)
    selected = LaboratoryRevision.objects.filter(pk__in=revision_ids)
    keys = selected.values_list("laboratory_id", "location_revision__location_id")
    locations = dict(keys)
    if len(locations) != len(revision_ids):
        raise ValidationError(STALE)
    share_lock(Laboratory, locations)
    share_lock(Location, [*locations.values(), *other])
    current = choices.in_bulk(revision_ids)
    if len(current) != len(revision_ids):
        raise ValidationError(STALE)
    return tuple(current[pk] for pk in revision_ids)


def _manager(actor):
    _writable()
    if not valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_laboratory_manager(current)
    return current


def _text(field, value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({field: "Give valid text."})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({field: "Give valid text."}) from None
    return value.strip()


def _place(revision_id, laboratory):
    if not valid_id(revision_id):
        raise ValidationError({"location_revision_id": OUTSIDE})
    place = LocationRevision.objects.filter(pk=revision_id).first()
    if not place or (laboratory.pk and place.location_id != laboratory.location_id):
        raise ValidationError(STALE)
    share_lock(Location, [place.location_id])
    if not Location.objects.filter(pk=place.location_id, revision=place.revision).exists():
        raise ValidationError(STALE)
    return place


def _snapshot(laboratory):
    return snapshot(laboratory) | {"revision": laboratory.revision}


def _save(actor, laboratory, *, name, address, location_revision_id, is_active, reason=""):
    if type(is_active) is not bool:
        raise ValidationError({"is_active": "Choose whether the referral laboratory is active."})
    name = _text("name", name)
    address = normalize_newlines(_text("address", address))
    before = _snapshot(laboratory) if laboratory.pk else {}
    previous_address = normalize_newlines(laboratory.address)
    place = _place(location_revision_id, laboratory)
    if place.is_active and place.kind == LocationKind.EXTERNAL:
        laboratory.location_id = place.location_id
        laboratory.location_revision = place
    elif not (
        before
        and laboratory.is_active
        and not is_active
        and (name, address) == (laboratory.name, previous_address)
    ):
        raise ValidationError({"location_revision_id": OUTSIDE})
    else:
        # Retirement at an unavailable place keeps its exact last outside identity.
        address = laboratory.address
    laboratory.name, laboratory.address, laboratory.is_active = name, address, is_active
    if before:
        # Compare equivalent line endings while keeping the exact audit snapshot.
        comparable = _snapshot(laboratory) | {"address": normalize_newlines(address)}
        if (before | {"address": previous_address}) == comparable:
            raise ValidationError("Change at least one detail before saving.")
        laboratory.revision += 1
    laboratory.full_clean()
    try:
        laboratory.save()
    except IntegrityError as exc:
        # A concurrent registration can win either key after validation.
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        fields = {
            "referrals_laboratory_code_key": "code",
            "referrals_laboratory_location_id_key": "location",
        }
        if field := fields.get(constraint):
            message = Laboratory._meta.get_field(field).error_messages["unique"]
            raise ValidationError({field: message}) from exc
        raise

    event = record_event(
        actor=actor,
        action=UPDATED if before else CREATED,
        obj=laboratory,
        before=before,
        after=_snapshot(laboratory),
        reason=reason,
    )
    LaboratoryRevision.objects.create(
        laboratory=laboratory,
        revision=laboratory.revision,
        code=laboratory.code,
        name=name,
        address=address,
        location_revision_id=laboratory.location_revision_id,
        is_active=is_active,
        actor=actor,
        recorded_at=event.occurred_at,
        reason=reason,
        audit_event=event,
    )
    return laboratory


@transaction.atomic
def create_laboratory(*, actor, code, name, address, location_revision_id, is_active=True):
    current = _manager(actor)
    laboratory = Laboratory(code=normalise_code(_text("code", code)))
    return _save(
        current,
        laboratory,
        name=name,
        address=address,
        location_revision_id=location_revision_id,
        is_active=is_active,
    )


@transaction.atomic
def update_laboratory(
    *,
    actor,
    laboratory_id,
    expected_revision,
    name,
    address,
    location_revision_id,
    is_active,
    reason,
):
    current = _manager(actor)
    if not valid_id(laboratory_id):
        raise ValidationError(STALE)
    laboratory = Laboratory.objects.select_for_update().filter(pk=laboratory_id).first()
    if (
        not laboratory
        or type(expected_revision) is not int
        or laboratory.revision != expected_revision
    ):
        raise ValidationError(STALE)
    reason = normalize_newlines(_text("reason", reason))
    if not reason or len(reason) > 1000:
        raise ValidationError({"reason": "Give a reason of up to 1,000 characters."})
    return _save(
        current,
        laboratory,
        name=name,
        address=address,
        location_revision_id=location_revision_id,
        is_active=is_active,
        reason=reason,
    )
