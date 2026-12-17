"""Opaque, single-action review evidence. Only the expected item is ever resolved."""

import hashlib
import json
import uuid
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from custody.material import valid_id

SALT = "referrals.dispatch"
CHANGED = "The case, material or send-out changed. Review the current details."


def changed():
    raise ValidationError(CHANGED, code="changed")


def digest(*facts):
    return salted_hmac(SALT, json.dumps(facts), algorithm="sha256").hexdigest()


def issue(user, action, case_id, reading, *, dispatch_id=None, line_id=None, handler_id=None):
    return signing.dumps(
        [[user.pk, action, case_id, dispatch_id, line_id], uuid.uuid4().hex, reading, handler_id],
        salt=SALT,
    )


@dataclass(frozen=True)
class Submission:
    pk: uuid.UUID
    reading: str
    handler_id: int | None


@sensitive_variables()
def read(user, action, case_id, dispatch_id, line_id, token):
    if (
        not valid_id(case_id)
        or (action != "sent" and not valid_id(dispatch_id))
        or (action == "return" and not valid_id(line_id))
        or not isinstance(token, str)
        or not token.isascii()
        or len(token) > 512
    ):
        changed()
    try:
        scope, key, reading, handler = signing.loads(token, salt=SALT)
        claim = Submission(uuid.UUID(key), reading, handler)
    except signing.BadSignature, TypeError, ValueError, AttributeError:
        changed()
    if scope != [user.pk, action, case_id, dispatch_id, line_id]:
        changed()
    return claim


def review_digest(actor, submission, line_id, location_revision_id, match):
    """The optional match is the canonical identifier, never a submitted value."""
    bound = f"return/1|{actor.pk}|{submission.hex}|{line_id}|{location_revision_id}|{match}"
    return hashlib.sha256(bound.encode()).hexdigest()
