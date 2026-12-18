"""One signed action against exact reviewed facts. Never put entered text in a claim."""

import json
import uuid
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac

from cases.corrections import EVIDENCE_MAX_AGE
from custody.material import valid_id

SALT = "consultations.return"
CHANGED = "The consultation, material or destination changed. Review the current details."


def changed():
    raise ValidationError(CHANGED, code="changed")


def digest(*facts):
    return salted_hmac(SALT, json.dumps(facts), algorithm="sha256").hexdigest()


@dataclass(frozen=True)
class Claim:
    submission: uuid.UUID
    reading: str
    handler_id: int | None


def issue(user, action, case_id, reading, *, batch_id=None, handler_id=None):
    return signing.dumps(
        [[user.pk, action, case_id, batch_id], uuid.uuid4().hex, reading, handler_id], salt=SALT
    )


def read(user, action, case_id, token, *, batch_id=None):
    if (
        not valid_id(case_id)
        or (batch_id is not None and not valid_id(batch_id))
        or not isinstance(token, str)
        or not token.isascii()
        or len(token) > 512
    ):
        changed()
    try:
        scope, key, reading, handler = signing.loads(token, salt=SALT, max_age=EVIDENCE_MAX_AGE)
        claim = Claim(uuid.UUID(key), reading, handler)
    except signing.BadSignature, ValueError, TypeError, AttributeError:
        changed()
    if scope != [user.pk, action, case_id, batch_id]:
        changed()
    return claim


def selected(line_ids, location_revision_id):
    if not valid_id(location_revision_id):
        raise ValidationError({"location_revision_id": "Choose an active outside location."})
    if (
        not isinstance(line_ids, (list, tuple))
        or not line_ids
        or not all(valid_id(pk) for pk in line_ids)
        or len(set(line_ids)) != len(line_ids)
    ):
        raise ValidationError({"line_ids": "Choose one or more different received items."})
    return sorted(line_ids)
