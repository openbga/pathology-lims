"""Optional station placement. Station services authorize the reader and hold the actor."""

from django.core.exceptions import ValidationError

from jobs.locks import share_lock

from . import evidence, material
from .models import Location, LocationKind, LocationRevision

INVALID = "Review the location and scan again."


def hold_locations(case_id, item, location_id, submission):
    """Hold the offered destination and any source of this case before the case lock.

    A tentative resolution is only for ordering locks. Verification re-reads the scanned
    item, the expected list and the handling heads after waiting for the case.
    """
    if not material.valid_id(location_id) or not submission.locations or not submission.heads:
        raise ValidationError(INVALID)
    source_id = None
    if item and item.case_id == case_id:
        source_id = (
            evidence.heads(case_id)
            .filter(kind=item.kind, item_id=item.pk)
            .values_list("destination__location_id", flat=True)
            .first()
        )
    if location_id not in share_lock(Location, [source_id, location_id]):
        raise ValidationError(INVALID)


def placement(location_id, submission):
    """A retired or edited choice is stale. A choice never available here is invalid."""
    places = evidence.offered(internal=True)
    if evidence.options(places) != submission.locations:
        if (
            not LocationRevision.objects.filter(location_id=location_id, is_active=True)
            .exclude(kind=LocationKind.EXTERNAL)
            .exists()
        ):
            raise ValidationError(INVALID)
        return None
    chosen = next((place for place in places if place.pk == location_id), None)
    if not chosen:
        raise ValidationError(INVALID)
    return LocationRevision.objects.get(location=chosen, revision=chosen.revision)


def still_current(entry):
    """An exact retry may see its own handling, but not present a later change as current."""
    return (
        evidence.heads(entry.case_id)
        .filter(kind=entry.kind, item_id=entry.item_id)
        .values_list("pk", flat=True)
        .first()
        == entry.pk
        and Location.objects.filter(
            pk=entry.proposed_location_id, revision=entry.destination.revision
        ).exists()
    )
