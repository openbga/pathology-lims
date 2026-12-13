"""The editable fields of a verified frozen report.

Keys name exact part groups. Build the list, the new content and the labels together
so that a form cannot retarget a diagnosis by changing a row index. A revision holds
only entered changes. Neither the list nor an error carries a source value.
"""

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from cases.days import wall_time
from clients.models import identifier_key
from signout.models import COMMENT_MAX, DIAGNOSIS_MAX

from . import cytology, marker_fields, referrals
from .content import shared_fields
from .models import ADDENDUM_TEXT_MAX, PRINTED_CALL_LOG, REFERRAL_SUMMARY
from .rules import checked_text

NO_CHANGES = "Change at least one printed detail before reviewing this amendment."
BAD_SELECTION = "Choose each field once from the fields of this report."
INVALID_DATE = "Enter a valid collection date in the form YYYY-MM-DD."
INVALID_TIME = "Enter a valid collection time in the form HH:MM."


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    limit: int
    required: bool
    identity: bool = False
    marker_attribute: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    marker_conflict: bool = False


_CASE = (
    Field("collected_on", "Collection date", 10, True),
    Field("collected_time", "Collection time", 5, False),
    Field("clinical_history", "Clinical history", 4000, False),
)
_NAMES = (
    Field("family_name", "Family name", 80, False, True),
    Field("given_names", "Given names", 120, False, True),
)
_IDENTIFIER = (
    Field("identifier_scheme", "Identifier scheme", 120, False, True),
    Field("identifier_issuer", "Identifier issuer", 120, False, True),
    Field("identifier_value", "Identifier", 60, False, True),
)
IDENTITY_KEYS = frozenset(field.key for field in _NAMES + _IDENTIFIER)


@sensitive_variables()
def submitted(values):
    """Keep the selection explicit, including intentional clears of optional fields."""
    if not isinstance(values, (tuple, list)):
        raise ValidationError({"values": BAD_SELECTION})
    result = {}
    for pair in values:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValidationError({"values": BAD_SELECTION})
        key, value = pair
        if not isinstance(key, str) or key in result:
            raise ValidationError({"values": BAD_SELECTION})
        result[key] = value
    return result


@sensitive_variables()
def _entries(source):
    """Yield metadata and a reference to each exact leaf in document order."""
    for row in source["diagnoses"]:
        parts = row["parts"]
        key = ",".join(parts)
        label = ", ".join(parts)
        yield (
            Field(f"diagnosis:{key}", f"Diagnosis ({label})", DIAGNOSIS_MAX, True),
            row,
            "diagnosis",
        )
        yield Field(f"comment:{key}", f"Comment ({label})", COMMENT_MAX, False), row, "comment"
    for row in source["parts"]:
        letter = row["designator"]
        yield Field(f"site:{letter}", f"Site ({letter})", 200, True), row, "site"
    for row in source.get("cytology", {}).get("parts", ()):
        letter = row["designator"]
        yield (
            Field(f"adequacy:{letter}", f"Adequacy ({letter})", cytology.ADEQUACY_MAX, True),
            row,
            "adequacy",
        )
    for field in _CASE:
        yield field, source["case"], field.key
    patient = source["patient"]
    for field in _NAMES:
        yield field, patient, field.key
    for field in _IDENTIFIER:
        yield field, patient["identifier"], field.key.removeprefix("identifier_")


@sensitive_variables()
def fields(source, *, identity, target=None, saved=None, referral=False):
    regular = tuple(field for field, _, _ in _entries(source) if identity or not field.identity)
    markers = tuple(
        Field(
            key,
            label,
            limit,
            False,
            marker_attribute=leaf,
            choices=choices,
            marker_conflict=conflict,
        )
        for key, label, limit, leaf, choices, conflict in marker_fields.fields(
            source, target or source, saved or {}
        )
    )
    if referral:
        return (
            regular
            + markers
            + (Field(referrals.SUMMARY, REFERRAL_SUMMARY, ADDENDUM_TEXT_MAX, True),)
        )
    return regular + markers


@sensitive_variables()
def _collection(case, proposed, *, revision=None):
    """Check the proposed day and clock reading against the receipt in the signed document."""
    if not proposed.keys() & {"collected_on", "collected_time"}:
        return None
    try:
        day = date.fromisoformat(case["collected_on"])
        if day.isoformat() != case["collected_on"]:
            raise ValueError
    except ValueError:
        raise ValidationError({"collected_on": INVALID_DATE}) from None
    received = datetime.fromisoformat(case["received_at"])
    if day > received.date():
        raise ValidationError({"collected_on": "Collection cannot be after receipt."})
    if case["collected_time"] is None:
        return None
    try:
        reading = datetime.combine(day, time.fromisoformat(case["collected_time"]))
        if revision is None:
            taken = wall_time(reading)
        else:
            # The deployment zone may have changed since the author saved this reading.
            if not revision.collection_zone or revision.collection_instant is None:
                raise ValueError
            taken = revision.collection_instant.astimezone(ZoneInfo(revision.collection_zone))
            if taken.fold or taken.replace(tzinfo=None) != reading:
                raise ValueError
        if taken.astimezone(UTC) > received:
            raise ValidationError({"collected_time": "Collection cannot be after receipt."})
        return taken
    except ValueError, OverflowError, ZoneInfoNotFoundError:
        raise ValidationError({"collected_time": INVALID_TIME}) from None


@sensitive_variables()
def _time(value):
    if not value:
        return None
    # A terminal 24:00 would move to the next day. Never silently wrap it to midnight.
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValidationError({"collected_time": INVALID_TIME})
    return time.fromisoformat(value).isoformat()


@sensitive_variables()
def _identity(patient):
    identifier = patient["identifier"]
    if not any(identifier.values()):
        patient["identifier"] = None
        if not patient["family_name"]:
            raise ValidationError({"family_name": "Give a family name or an identifier."})
    elif not identifier["scheme"]:
        raise ValidationError({"identifier_scheme": "Give the scheme for the identifier."})
    elif not identifier_key(identifier["value"]):
        raise ValidationError({"identifier_value": "Give an identifier with a letter or digit."})


@sensitive_variables()
def _apply(
    source,
    values,
    *,
    target=None,
    saved=None,
    correct_call_log=False,
    referral=None,
    referral_required=False,
):
    """Apply the specified replacements to a copy. A correction to collection
    does not recalculate the separately signed age from a live birth date."""
    corrected = deepcopy(shared_fields(source))
    patient = corrected["patient"]
    if patient["identifier"] is None:
        patient["identifier"] = {"scheme": "", "issuer": "", "value": ""}
    proposed = {}
    changes = []
    entries = {field.key: (field, owner, leaf) for field, owner, leaf in _entries(corrected)}
    remaining = values.copy()
    for key, (field, owner, leaf) in entries.items():
        if key not in values:
            continue
        value = checked_text(remaining.pop(key), key, field.limit, required=field.required)
        if (
            "\n" in value
            and not key.startswith(("comment:", "diagnosis:", "adequacy:"))
            and key != "clinical_history"
        ):
            raise ValidationError({key: "Enter this detail on one line."})
        stored = _time(value) if key == "collected_time" else value
        if stored != owner[leaf]:
            proposed[key] = value
            owner[leaf] = stored
            if leaf == "adequacy":
                for stamp in cytology.CORRECTION:
                    owner.pop(stamp, None)
            changes.append(field.label)
    marker_values, marker_labels = marker_fields.apply(
        corrected, target or source, remaining, saved or {}
    )
    proposed.update(marker_values)
    changes.extend(marker_labels)
    if referral:
        previous = target.get("amendment", {})
        addition = previous.get("preserved") or target.get("addition", {})
        if "referral" not in addition:
            raise ValidationError({"values": BAD_SELECTION})
        summary = checked_text(
            remaining.pop(referrals.SUMMARY, None), referrals.SUMMARY, ADDENDUM_TEXT_MAX
        )
        earlier = previous.get("referral", {}).get("summary", addition["text"])
        if summary == earlier and not referral_required:
            raise ValidationError({referrals.SUMMARY: "Enter a different local summary."})
        proposed[referrals.SUMMARY] = summary
        changes.append(REFERRAL_SUMMARY)
        corrected.setdefault("amendment", {})["referral"] = {
            **referral.projection,
            "summary": summary,
            "withdrawn": referral.withdrawn,
        }
    if remaining:
        raise ValidationError({"values": BAD_SELECTION})
    if correct_call_log:
        changes.append(PRINTED_CALL_LOG)
    if not changes:
        raise ValidationError(NO_CHANGES, code="no_changes")
    if proposed.keys() & IDENTITY_KEYS:
        _identity(patient)
    else:
        # An absent identifier has no scheme, issuer or value in a signed report.
        patient["identifier"] = source["patient"]["identifier"]
    return corrected, proposed, changes


@sensitive_variables()
def revision_values(
    source,
    values,
    *,
    target=None,
    saved=None,
    correct_call_log=False,
    referral=None,
    referral_required=False,
):
    """Resolve new clock readings once, in the deployment zone at the time of the edit."""
    corrected, proposed, changes = _apply(
        source,
        values,
        target=target,
        saved=saved,
        correct_call_log=correct_call_log,
        referral=referral,
        referral_required=referral_required,
    )
    return proposed, changes, _collection(corrected["case"], proposed)


@sensitive_variables()
def correction(
    source, values, *, revision=None, target=None, referral=None, referral_required=False
):
    corrected, proposed, changes = _apply(
        source,
        values,
        target=target,
        saved=revision.amendment_values if revision is not None else None,
        correct_call_log=revision is not None and revision.correct_call_log,
        referral=referral,
        referral_required=referral_required,
    )
    _collection(corrected["case"], proposed, revision=revision)
    return corrected, proposed, changes
