"""Amend a numbered intraoperative review without changing the original ledger.

The assigned author made the original comparison. An amendment is a new act
by its signer, against the exact shared findings in that replacement.
"""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import connection
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors, scope
from accounts.models import User
from cases.selectors import readable_cases
from intraoperative.models import PRELIMINARY_LIMIT, Kind, Outcome
from intraoperative.reporting import CORRECTION

from . import content
from .call_models import COMMUNICATIONS, CallEntry
from .rules import checked_text

STALE_CALL = (
    "Choose a current communication with a clinician on this case at or after consultation receipt."
)
RENEW = "Choose a correlation for this consultation against the corrected report."
DEFERRAL = (("yes", "Yes"), ("no", "No"))


def selected(values):
    return {
        key: value
        for key, value in values.items()
        if key.startswith("intraoperative:") and key.endswith(":call")
    }


@contextmanager
@sensitive_variables()
def hold_parties(actor, case_id, values):
    """Lock hints only. Recheck the immutable choice on the locked order.

    Hold actors in gate order. The returned clinician and affiliation keys
    join the existing ordered directory locks before the case lock.
    """
    if not values:
        yield ()
        return
    numbers = set()
    for key, value in values.items():
        if (
            not isinstance(value, str)
            or not re.fullmatch("[1-9][0-9]{0,9}", value)
            or int(value) >= 2**31
        ):
            raise ValidationError({key: STALE_CALL})
        numbers.add(int(value))
    parties = tuple(
        CallEntry.objects.filter(
            case_id=case_id,
            case_id__in=readable_cases(actor),
            sequence__in=numbers,
            kind__in=COMMUNICATIONS,
            affiliation__isnull=False,
        ).values_list("speaker_id", "client_id", "site_id", "clinician_id", "affiliation_id")
    )
    if len(parties) != len(numbers):
        raise ValidationError(STALE_CALL)
    people = {row[0] for row in parties} - {actor.pk}
    with scope(hold_actors([actor, *(User(pk=person) for person in people)])):
        yield parties


@dataclass(frozen=True, repr=False)
class Conversation:
    sequence: int
    speaker: str
    occurred_at: datetime
    available: bool

    @property
    def label(self):
        instant = datetime.fromisoformat(content.local_instant(self.occurred_at))
        local = instant.replace(tzinfo=None).isoformat(sep=" ")
        offset = content._offset_text(instant.utcoffset())
        return f"Communication {self.sequence} · {self.speaker} · {local} (UTC{offset})"


@sensitive_variables()
def conversations(case_id):
    """Only within the authorized amendment reading. Return no recipient or call text."""
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT sequence, speaker_name, occurred_at, available
               FROM reports_intraoperative_calls(%s) ORDER BY sequence""",
            [case_id],
        )
        return {str(row[0]): Conversation(*row) for row in cursor.fetchall()}


def _prefix(row):
    return f"intraoperative:{row['number']}:"


def _label(row, field):
    return f"{field} (consultation {row['number']}, part {row['designator']})"


def _has_material(row):
    return row["kind"] == Kind.GROSS or bool(row["materials"])


def _options(row, calls):
    received = datetime.fromisoformat(row["received_at"])
    return tuple(
        (value, call.label)
        for value, call in calls.items()
        if call.sequence != row["call_sequence"] and call.available and call.occurred_at >= received
    )


def _diagnosed(source):
    return {letter for draft in source["diagnoses"] for letter in draft["parts"]}


@sensitive_variables()
def fields(source, calls):
    diagnosed = _diagnosed(source)
    for row in source.get("intraoperative", {}).get("entries", ()):
        prefix = _prefix(row)
        yield prefix + "preliminary", _label(row, "Preliminary diagnosis"), PRELIMINARY_LIMIT, ()
        if _has_material(row):
            yield prefix + "deferred", _label(row, "Preliminary deferral"), 3, DEFERRAL
        yield prefix + "call", _label(row, "Communication"), 10, _options(row, calls)
        outcomes = tuple(
            (key, label)
            for key, label in Outcome.choices
            if row["designator"] in diagnosed or key == Outcome.DEFERRED
        )
        yield prefix + "outcome", _label(row, "Correlation"), 12, outcomes


@sensitive_variables()
def apply(corrected, remaining, proposed, changes, calls):
    """Only a fresh, explicit choice can cover changed facts, even for the same outcome."""
    if "intraoperative" not in corrected:
        return
    affected = {
        letter
        for key in proposed
        if key.startswith(("diagnosis:", "comment:"))
        for letter in key.split(":")[1].split(",")
    }
    diagnosed = _diagnosed(corrected)
    for row in corrected["intraoperative"]["entries"]:
        prefix = _prefix(row)
        before = len(changes)
        key = prefix + "preliminary"
        if key in remaining:
            text = checked_text(remaining.pop(key), key, PRELIMINARY_LIMIT)
            if text != row["preliminary"]:
                row["preliminary"] = proposed[key] = text
                changes.append(_label(row, "Preliminary diagnosis"))
        key = prefix + "deferred"
        if key in remaining:
            value = remaining.pop(key)
            if not _has_material(row) or not isinstance(value, str) or value not in dict(DEFERRAL):
                raise ValidationError({key: "Check the deferral and the original material."})
            if row["deferred"] != (value == "yes"):
                row["deferred"] = value == "yes"
                proposed[key] = value
                changes.append(_label(row, "Preliminary deferral"))
        key = prefix + "call"
        if key in remaining:
            value = remaining.pop(key)
            if not isinstance(value, str) or value not in dict(_options(row, calls)):
                raise ValidationError({key: STALE_CALL})
            call = calls[value]
            row.update(
                call_sequence=call.sequence,
                reported_at=content.local_instant(call.occurred_at),
                speaker_name=call.speaker,
            )
            proposed[key] = value
            changes.append(_label(row, "Communication"))
        key = prefix + "outcome"
        renew = before != len(changes) or row["designator"] in affected
        if key not in remaining:
            if renew:
                raise ValidationError({key: RENEW})
            continue
        outcome = remaining.pop(key)
        if outcome not in Outcome.values or (
            row["designator"] not in diagnosed and outcome != Outcome.DEFERRED
        ):
            raise ValidationError({key: "Choose an available correlation."})
        if not renew and outcome == row["outcome"]:
            continue
        if str(row["call_sequence"]) not in calls:
            raise ValidationError({prefix + "call": STALE_CALL})
        row["outcome"] = proposed[key] = outcome
        changes.append(_label(row, "Correlation"))
        for stamp in CORRECTION:
            row.pop(stamp, None)


@sensitive_variables()
def attribute(section, changes, attribution):
    """Stamp renewed rows only, keeping the original review and all unrelated corrections."""
    return {
        **section,
        "entries": [
            row | attribution if _label(row, "Correlation") in changes else row
            for row in section["entries"]
        ],
    }
