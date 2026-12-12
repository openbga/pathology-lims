"""Signed observations. A submission names its operator, action and selected records.

Only the digest of the reviewed facts leaves the server. An identifier submitted
for scanning never participates in the digest.
"""

import hashlib
import json
import uuid

from django.core import signing
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from custody.material import valid_id
from stations.submissions import Submission

from .models import NAME_MAX

SALT = "processing.submission"
INVALID = "Open this page again and review the current cassettes."
CHANGED = "The work changed. Review the current cassettes before confirming again."


def selection(processor, program, block_ids):
    errors = {}
    for field, name in (("processor", processor), ("program", program)):
        if not isinstance(name, str) or not name.strip() or "\x00" in name:
            errors[field] = f"Enter the {field} name."
        elif len(name.strip()) > NAME_MAX:
            errors[field] = f"Use at most {NAME_MAX} characters."
    if (
        not isinstance(block_ids, (tuple, list))
        or not block_ids
        or not all(map(valid_id, block_ids))
        or len(block_ids) != len(set(block_ids))
    ):
        errors["block_ids"] = "Choose at least one cassette and select each only once."
    if errors:
        raise ValidationError(errors)
    return processor.strip(), program.strip(), sorted(block_ids)


def digest(*facts):
    return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


def material(row):
    """Only changes to the selected cassette or its history affect this check."""
    return digest(
        row.item.case_id,
        row.part_id,
        row.item.pk,
        row.revisions,
        row.status,
        row.expected_id,
        row.scan_id,
        row.repeats,
        [(run.run_id, bool(run.ended_at)) for run in row.other_runs],
        bool(row.embedded_at),
    )


def embedding(row):
    # Embedding is independent of any run. The same block can be shown on
    # several run pages or on the case itself.
    return digest(row.item.case_id, row.part_id, row.item.pk, row.revisions, row.status)


def start(processor, program, rows):
    return digest(processor, program, [material(row) for row in rows])


def end(roster, scan_ids):
    # Sealing depends on membership, repeated runs and recorded attempts. Changes
    # to the cases themselves, including closure, do not change this ledger.
    return digest(sorted(roster), sorted(scan_ids))


def issue(user, operation, *keys, material, locations="", heads=""):
    return signing.dumps(
        [[user.pk, operation, *keys], uuid.uuid4().hex, material, locations, heads],
        salt=SALT,
    )


@sensitive_variables()
def read(user, token, operation, *keys):
    if (
        not isinstance(token, str)
        or len(token) > 512
        or not token.isascii()
        or not all(map(valid_id, keys))
    ):
        raise ValidationError(INVALID)
    try:
        scope, key, material, locations, heads = signing.loads(token, salt=SALT)
        submission = Submission(uuid.UUID(key), material, None, None, None, locations, heads)
    except signing.BadSignature, ValueError, TypeError, AttributeError:
        raise ValidationError(INVALID) from None
    if scope != [user.pk, operation, *keys]:
        raise ValidationError(INVALID)
    return submission
