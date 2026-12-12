"""Signed form state for one scan or inventory start.

The browser receives only a digest of the work, permanent record keys and a fresh retry key.
The digest is checked against a new reading under the case lock.
"""

import uuid
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from cases.models import Case

from .models import Kind, Station
from .permissions import require_scanner

INVALID = "Open this scan page again and check the current identifiers."
SALT = "stations.submission"
SOURCES = {
    Station.GROSSING: (Kind.PART,),
    Station.EMBEDDING: (Kind.BLOCK,),
    Station.MICROTOMY: (Kind.BLOCK, Kind.PART),
    Station.STAINING: (Kind.SLIDE,),
    Station.ASSEMBLY: (Kind.CASE,),
}


@dataclass(frozen=True)
class Selection:
    station: Station
    case_id: int | None = None
    kind: str = ""
    item_id: int | None = None


LOOKUP = Selection(Station.LOOKUP)


def selection(user, station, case_id, kind, item_id):
    require_scanner(user, station)
    if (
        not isinstance(station, str)
        or kind not in SOURCES.get(station, ())
        or any(type(key) is not int or not 1 <= key < 2**63 for key in (case_id, item_id))
        or (kind == Kind.CASE and item_id != case_id)
    ):
        raise Case.DoesNotExist
    return Selection(Station(station), case_id, kind, item_id)


@dataclass(frozen=True)
class Submission:
    pk: uuid.UUID
    material: str
    confirmed: int | None
    inventory: int | None
    scanned: int | None
    locations: str
    heads: str


def _scope(user, target, start):
    return [user.pk, target.station, target.case_id, target.kind, target.item_id, start]


def issue(
    user,
    target,
    material="",
    confirmed=None,
    inventory=None,
    *,
    scanned=None,
    locations="",
    heads="",
):
    # Starting a count replaces the current list. Bind the count the operator saw as well.
    scope = _scope(user, target, start=scanned is not None)
    return signing.dumps(
        [scope, uuid.uuid4().hex, material, confirmed, inventory, scanned, locations, heads],
        salt=SALT,
    )


@sensitive_variables()
def read(user, target, token, *, start=False):
    if not isinstance(token, str) or len(token) > 512 or not token.isascii():
        raise ValidationError(INVALID)
    try:
        fields = signing.loads(token, salt=SALT)
        # A signed page issued before custody cannot propose a placement.
        if len(fields) == 6:
            fields.extend(["", ""])
        scope, key, material, confirmed, inventory, scanned, locations, heads = fields
        submission = Submission(
            uuid.UUID(key), material, confirmed, inventory, scanned, locations, heads
        )
    except signing.BadSignature, ValueError, TypeError, AttributeError:
        raise ValidationError(INVALID) from None
    if scope != _scope(user, target, start):
        raise ValidationError(INVALID)
    return submission
