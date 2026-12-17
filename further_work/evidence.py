"""Actor-bound, single-operation submissions. No narrative, scan or patient value in forms."""

import hashlib
import json
import uuid
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from custody.material import valid_id

SALT = "further_work.review"
CHANGED = "The work changed. Review the case and its current orders before trying again."


def digest(*facts):
    return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


def panel_digest(base, panel, stains):
    """One immutable panel revision includes the reviewed retirement count at each position."""
    return digest(base, panel.pk, [(row.pk, row.data_sha256) for row in stains])


def issue(user, action, case_id, order_id, reading):
    """For place_panel the subject of the action is the panel revision, before any order exists."""
    return signing.dumps(
        [[user.pk, action, case_id, order_id], uuid.uuid4().hex, reading], salt=SALT
    )


@dataclass(frozen=True)
class Submission:
    pk: uuid.UUID
    reading: str


@sensitive_variables()
def read(user, action, case_id, order_id, token):
    if (
        not valid_id(case_id)
        or (action != "place" and not valid_id(order_id))
        or not isinstance(token, str)
        or len(token) > 512
        or not token.isascii()
    ):
        raise ValidationError(CHANGED, code="changed")
    try:
        scope, key, reading = signing.loads(token, salt=SALT)
        submission = Submission(uuid.UUID(key), reading)
    except signing.BadSignature, TypeError, AttributeError, ValueError:
        raise ValidationError(CHANGED, code="changed") from None
    if scope != [user.pk, action, case_id, order_id]:
        raise ValidationError(CHANGED, code="changed")
    return submission


def match_digest(actor, submission, run_id, order, identifier):
    """Only a match carries evidence. Never store unmatched input or a digest of it."""
    bound = (
        f"further_work/1|{actor.pk}|{submission.pk.hex}|{run_id}|"
        f"{order.stain_revision_id}|{order.checksum}|{identifier}"
    )
    return hashlib.sha256(bound.encode()).hexdigest()
