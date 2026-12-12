"""Sign a reading for one operation, without putting submitted labels into retry evidence."""

import hashlib
import json
import uuid
from dataclasses import replace

from django.core import signing
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from catalog.models import StainKind
from custody.material import valid_id
from stations.submissions import Submission

from .models import NAME_MAX, REASON_MAX, REFERENCE_MAX, Outcome, Reaction

SALT = "stain_runs.submission"
INVALID = "Open this page again and review the current slides."
CHANGED = "The work changed. Review the current slides before confirming again."


def _text(name, value, limit, *, required=True):
    if not isinstance(value, str) or "\x00" in value or (required and not value.strip()):
        raise ValidationError({name: f"Enter the {name.replace('_', ' ')}."})
    value = value.strip()
    if len(value) > limit:
        raise ValidationError({name: f"Use at most {limit} characters."})
    return value


def selection(stainer, slide_ids):
    stainer = _text("stainer", stainer, NAME_MAX)
    if (
        not isinstance(slide_ids, (tuple, list))
        or not slide_ids
        or not all(map(valid_id, slide_ids))
        or len(slide_ids) != len(set(slide_ids))
    ):
        raise ValidationError({"slide_ids": "Choose at least one slide and select each only once."})
    return stainer, sorted(slide_ids)


def asks_fluorescent(stain):
    return stain.needs_control and stain.kind != StainKind.IHC


def declaration(stain, fluorescent):
    if asks_fluorescent(stain):
        if type(fluorescent) is not bool:
            raise ValidationError({"fluorescent": "Select Yes or No."})
    elif fluorescent is not None:
        raise ValidationError("A fluorescence declaration does not apply to this run.")


def paired(stain, fluorescent):
    return stain.needs_control and (stain.kind == StainKind.IHC or fluorescent is True)


def completion(stain, fluorescent, control_reference, reaction, positive, negative):
    """Reject mismatched fields. Only explicit complete acceptance satisfies a requirement."""
    reference = _text("control_reference", control_reference, REFERENCE_MAX, required=False)
    fields = dict(reaction=reaction, positive=positive, negative=negative)
    if not stain.needs_control:
        if reference or any(value != "" for value in fields.values()):
            raise ValidationError("This revision does not require a control.")
        return dict(outcome=Outcome.NOT_REQUIRED, control_reference="", reason="", **fields)
    names = ("positive", "negative") if paired(stain, fluorescent) else ("reaction",)
    errors = {}
    for key, value in fields.items():
        if key in names and value not in Reaction.values:
            errors[key] = "Select Acceptable, Unacceptable or Missing."
        if key not in names and value != "":
            raise ValidationError("Review the control fields for this run.")
    if errors:
        raise ValidationError(errors)
    values = {fields[key] for key in names}
    if not reference and values != {Reaction.MISSING}:
        raise ValidationError({"control_reference": "Enter the control slide reference."})
    if Reaction.UNACCEPTABLE in values:
        outcome = Outcome.UNACCEPTABLE
    elif Reaction.MISSING in values:
        outcome = Outcome.MISSING
    else:
        outcome = Outcome.ACCEPTABLE
    return dict(outcome=outcome, control_reference=reference, reason="", **fields)


def abandonment(reason):
    return dict(
        outcome=Outcome.ABANDONED,
        control_reference="",
        reaction="",
        positive="",
        negative="",
        reason=_text("reason", reason, REASON_MAX),
    )


def _digest(*facts):
    return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


def material(row):
    return _digest(
        row.item.case_id,
        row.part_id,
        row.block_id,
        row.item.pk,
        row.revisions,
        row.stain_revision_id,
        row.checksum,
        row.status,
        row.expected_id,
        row.scan_id,
        row.repeats,
        [(visit.run_id, visit.outcome) for visit in row.control.history],
    )


def start(stainer, rows):
    return _digest(stainer, [material(row) for row in rows])


def ledger(run, rows, attempts):
    return _digest(
        run.pk,
        run.stain_revision_id,
        run.checksum,
        run.fluorescent,
        [material(row) for row in rows],
        [attempt.scan_id for attempt in attempts],
    )


def station(submission, run_id, expected_id):
    # The database checks this distinction from a generic Staining observation.
    key = f"stain_runs/1|{run_id}|{expected_id}|{submission.pk.hex}|{submission.material}"
    return replace(submission, material=hashlib.sha256(key.encode()).hexdigest())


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
