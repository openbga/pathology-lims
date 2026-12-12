"""Evidence of the material, custody and location choices shown on a form.

Only a proposed station placement depends on this evidence. In particular, a change of
handling must never invalidate the list of slides in an assembly inventory.
"""

import hashlib
import json
import uuid
from base64 import urlsafe_b64encode
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Subquery

from .models import Action, CustodyEvent, Location, LocationKind, LocationRevision

INVALID = "Open this item again and review its current location."
STALE = "The item or locations changed. Check the current details before saving again."
SALT = "custody.handover"


def _digest(facts):
    digest = hashlib.sha256(json.dumps(facts).encode()).digest()
    return urlsafe_b64encode(digest).decode().rstrip("=")


def offered(*, internal=False):
    places = Location.objects.filter(is_active=True)
    if internal:
        # Read the complete internal menu and its boundary in one statement. A page
        # still needs one_reading() to align its separate material and custody reads.
        latest = LocationRevision.objects.order_by("-pk").values("pk")[:1]
        places = places.exclude(kind=LocationKind.EXTERNAL).annotate(
            catalog_boundary=Subquery(latest)
        )
    return tuple(places)


def options(locations):
    """Sign only complete menus. A filtered menu would need its own eligibility check."""
    if locations and hasattr(locations[0], "catalog_boundary"):
        return f"internal:{locations[0].catalog_boundary}"
    return _digest([(place.pk, place.revision) for place in locations])


def heads(case_id):
    """PostgreSQL ensures that each successor has a greater id than its predecessor."""
    return (
        CustodyEvent.objects.filter(case_id=case_id)
        .exclude(action=Action.OBSERVED)
        .order_by("kind", "item_id", "-id")
        .distinct("kind", "item_id")
    )


def station_heads(expected):
    # All items expected at one step have the same kind and case. Absence means Unknown.
    latest = heads(expected[0].case_id).filter(
        kind=expected[0].kind, item_id__in=[item.pk for item in expected]
    )
    return _digest(list(latest.values_list("item_id", "pk", "destination__location__revision")))


def individual_heads(items):
    """One station_heads digest per expected item, even across several cases.

    A run can select any single row for the next scan. Material keys are unique
    within a kind and the caller supplies only its authorized, single-kind rows.
    """
    if not items:
        return {}
    latest = (
        CustodyEvent.objects.filter(
            kind=items[0].kind,
            case_id__in={item.case_id for item in items},
            item_id__in=[item.pk for item in items],
        )
        .exclude(action=Action.OBSERVED)
        .order_by("item_id", "-id")
        .distinct("item_id")
        .values_list("item_id", "pk", "destination__location__revision")
    )
    found = {row[0]: _digest([row]) for row in latest}
    unknown = _digest([])
    return {item.pk: found.get(item.pk, unknown) for item in items}


@dataclass(frozen=True)
class Claim:
    submission: uuid.UUID
    material: tuple
    previous_id: int | None
    handler_id: int | None
    source_id: int | None
    source_revision: int | None
    locations: str


def issue(user, material, latest, locations, *, correction=False):
    item = material.item
    source = latest.destination.location if latest and latest.destination_id else None
    return signing.dumps(
        [
            [user.pk, item.case_id, item.kind, item.pk, correction],
            uuid.uuid4().hex,
            material.revisions,
            latest and latest.pk,
            latest and latest.handler_id,
            source and source.pk,
            source and source.revision,
            options(locations),
        ],
        salt=SALT,
    )


def read(user, case_id, kind, item_id, correction, token):
    if not isinstance(token, str) or not token.isascii() or len(token) > 512:
        raise ValidationError(INVALID)
    try:
        scope, key, revisions, previous, handler, source, revision, places = signing.loads(
            token, salt=SALT
        )
        claim = Claim(uuid.UUID(key), tuple(revisions), previous, handler, source, revision, places)
    except signing.BadSignature, ValueError, TypeError, AttributeError:
        raise ValidationError(INVALID) from None
    if scope != [user.pk, case_id, kind, item_id, correction]:
        raise ValidationError(INVALID)
    return claim
