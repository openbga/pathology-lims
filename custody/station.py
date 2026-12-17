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
    # Old digest-only pages cannot prove membership after a catalog change. Exact
    # retries have already returned before this point, and blank scans skip placement.
    stamp = submission.locations
    if not isinstance(stamp, str) or not stamp.startswith("internal:"):
        raise ValidationError(INVALID)
    boundary = stamp.removeprefix("internal:")
    if not boundary.isascii() or not boundary.isdigit() or not material.valid_id(int(boundary)):
        raise ValidationError(INVALID)
    # Check eligibility *after* finding the last revision at the signed boundary.
    # A currently active location could have been retired when the page was read.
    offered = (
        LocationRevision.objects.filter(location_id=location_id, pk__lte=int(boundary))
        .select_related("location")
        .order_by("-revision")
        .first()
    )
    if not offered or not offered.is_active or offered.kind == LocationKind.EXTERNAL:
        raise ValidationError(INVALID)
    return offered if offered.location.revision == offered.revision else None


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
