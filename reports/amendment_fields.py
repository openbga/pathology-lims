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
from catalog import gynecology as catalog
from catalog.models import GynecologyKind
from clients.models import identifier_key
from signout.models import COMMENT_MAX, DIAGNOSIS_MAX

from . import (
    clinical_fields,
    cytology,
    gynecology,
    intraoperative_fields,
    marker_fields,
    referrals,
)
from .content import shared_fields
from .models import ADDENDUM_TEXT_MAX, PRINTED_CALL_LOG, REFERRAL_SUMMARY
from .rules import checked_text

NO_CHANGES = "Change at least one printed detail before reviewing this amendment."
BAD_SELECTION = "Choose each field once from the fields of this report."
INVALID_DATE = "Enter a valid collection date in the form YYYY-MM-DD."
INVALID_TIME = "Enter a valid collection time in the form HH:MM."
FINDING_CHANGED = "Choose a current result from the laboratory's list and save again."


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

    @property
    def finding(self):
        return self.key.startswith("gynecology:")

    @property
    def intraoperative(self):
        return self.key.startswith("intraoperative:")

    @property
    def result(self):
        return self.key.startswith(clinical_fields.PREFIX)

    def unavailable(self, values):
        choice = (
            self.finding
            or self.result
            or (self.intraoperative and not self.key.endswith(":preliminary"))
        )
        return choice and self.key in values and values[self.key] not in dict(self.choices)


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
def findings(values):
    """Only the explicit replacements need current choices and supervisory authority."""
    return {key: value for key, value in values.items() if key.startswith("gynecology:")}


@sensitive_variables()
def _choice_ids(values):
    for key, value in values.items():
        if (
            not isinstance(value, str)
            or not re.fullmatch("[1-9][0-9]{0,18}", value)
            or int(value) >= 2**63
        ):
            raise ValidationError({key: FINDING_CHANGED})
        yield int(value)


@sensitive_variables()
def hold_findings(selected):
    """Hold all selected parents in key order before taking the patient and case locks."""
    ids = set(_choice_ids(selected))
    try:
        held = catalog.hold_choices(ids)
    except ValidationError:
        raise ValidationError(FINDING_CHANGED, code="changed") from None
    return max(row.created_at for row in held.values())


@sensitive_variables()
def _findings(section):
    yield "gynecology:interpretation", "Interpretation", section, GynecologyKind.INTERPRETATION
    for part in section["parts"]:
        letter = part["designator"]
        yield f"gynecology:adequacy:{letter}", f"Adequacy ({letter})", part, GynecologyKind.ADEQUACY


@sensitive_variables()
def _choices(section):
    options = {
        kind: tuple(
            (str(row.pk), f"{row.wording} ({row.code}, revision {row.sequence})")
            for row in catalog.offered(kind)
        )
        for kind in GynecologyKind
    }
    return tuple(
        Field(key, label, 19, True, choices=options[kind])
        for key, label, _, kind in _findings(section)
    )


@sensitive_variables()
def _replace_findings(corrected, remaining, proposed, changes):
    selected = findings(remaining)
    if not selected or "gynecology" not in corrected:
        return
    ids = set(_choice_ids(selected))
    revisions = {
        str(row.pk): row
        for kind in GynecologyKind
        for row in catalog.offered(kind).filter(pk__in=ids)
    }
    section = corrected["gynecology"]
    for key, label, owner, kind in _findings(section):
        if key not in selected:
            continue
        value = remaining.pop(key)
        row = revisions.get(value)
        if row is None or row.kind != kind:
            raise ValidationError({key: FINDING_CHANGED})
        old = owner[kind]
        # Reordering a choice or changing release permission alone does not correct a result.
        if (row.choice_id, row.wording, row.is_negative) == (
            old["choice_id"],
            old["wording"],
            old["is_negative"],
        ):
            continue
        owner[kind] = gynecology.choice(row)
        proposed[key] = value
        changes.append(label)
    corrected["diagnoses"] = gynecology.diagnoses(section)


@sensitive_variables()
def _entries(source):
    """Yield metadata and a reference to each exact leaf in document order."""
    for row in () if "gynecology" in source else source["diagnoses"]:
        parts = row["parts"]
        key = ",".join(parts)
        label = ", ".join(parts)
        yield (
            Field(f"diagnosis:{key}", f"Diagnosis ({label})", DIAGNOSIS_MAX, True),
            row,
            "diagnosis",
        )
        yield Field(f"comment:{key}", f"Comment ({label})", COMMENT_MAX, False), row, "comment"
    # Earlier consultations can share the case type without this signed section. A clinical
    # specimen can be recorded without a site.
    site_required = not source.keys() & {"consultation", "clinical"}
    for row in source["parts"]:
        letter = row["designator"]
        yield Field(f"site:{letter}", f"Site ({letter})", 200, site_required), row, "site"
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
def _results(source, saved, corrections):
    """A choice for each test with a reviewed correction, or with one the draft chose before."""
    if "clinical" not in source:
        return ()
    if corrections is None:
        corrections = clinical_fields.corrections(source)
    offered = {row.key: row for row in corrections}
    return tuple(
        Field(key, label, 19, True, choices=offered[key].choices if key in offered else ())
        for key, label, _, _ in clinical_fields._tests(source["clinical"])
        if key in saved or (key in offered and offered[key].choices)
    )


@sensitive_variables()
def fields(
    source,
    *,
    identity,
    target=None,
    saved=None,
    referral=False,
    supervise=False,
    calls=None,
    corrections=None,
):
    regular = tuple(field for field, _, _ in _entries(source) if identity or not field.identity)
    regular = _results(source, saved or {}, corrections) + regular
    if supervise and "gynecology" in source:
        regular = _choices(source["gynecology"]) + regular
    if "intraoperative" in source:
        regular += tuple(
            Field(key, label, limit, True, choices=choices)
            for key, label, limit, choices in intraoperative_fields.fields(source, calls or {})
        )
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
    calls=None,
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
    clinical_fields.apply(corrected, remaining, proposed, changes)
    _replace_findings(corrected, remaining, proposed, changes)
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
    intraoperative_fields.apply(corrected, remaining, proposed, changes, calls or {})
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
    calls=None,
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
        calls=calls,
    )
    return proposed, changes, _collection(corrected["case"], proposed)


@sensitive_variables()
def correction(
    source,
    values,
    *,
    revision=None,
    target=None,
    referral=None,
    referral_required=False,
    calls=None,
):
    corrected, proposed, changes = _apply(
        source,
        values,
        target=target,
        saved=revision.amendment_values if revision is not None else None,
        correct_call_log=revision is not None and revision.correct_call_log,
        referral=referral,
        referral_required=referral_required,
        calls=calls,
    )
    _collection(corrected["case"], proposed, revision=revision)
    return corrected, proposed, changes
