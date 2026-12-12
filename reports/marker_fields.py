"""Editable leaves of frozen marker results.

A shared result comes only from the latest verified shared version. An addendum result
comes only from the selected target, with any earlier correction on that same chain.
The original addition and its signature are never edited. A new correction gets its
own attribution at signing.
"""

import re
from copy import deepcopy
from datetime import UTC, datetime

from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from catalog.models import MarkerChoice, MarkerChoiceRevision
from catalog.selectors import offered_marker_choices
from jobs.locks import share_lock
from signout import marker_values
from signout.marker_projection import choice_data

from .rules import checked_text

ATTRIBUTES = (
    ("choice", "Marker result", 19),
    ("narrative", "Marker text", marker_values.NARRATIVE_MAX),
    ("intensity", "Marker intensity", marker_values.QUANTITY_MAX),
    ("intensity_unit", "Marker intensity unit", marker_values.UNIT_MAX),
    ("proportion", "Marker proportion", marker_values.QUANTITY_MAX),
    ("proportion_unit", "Marker proportion unit", marker_values.UNIT_MAX),
)
CHOICE_CHANGED = "Choose a current result from the laboratory's list."
IDENTITY = {"part", "output", "kind", "code", "name", "revision"}
ATTRIBUTION = {"recorder", "recorded_at"}
RESULT = {leaf for leaf, _, _ in ATTRIBUTES}


@sensitive_variables()
def _check_section(section, case, letters, *, addition=False, correction=False):
    """A label exposed in a draft editor must be an unambiguous output identifier."""
    if "markers" not in section:
        return
    rows = section["markers"]
    if not isinstance(rows, list) or not rows or (addition and len(rows) != 1):
        raise ValueError
    seen = set()
    for row in rows:
        letter, output = row["part"], row["output"]
        if letter not in letters:
            raise ValueError
        stem = r"FWORK-[1-9][0-9]*" if addition else letter + r"(?:[1-9][0-9]*)?"
        corrected = "corrected_in" in row
        recorded = datetime.fromisoformat(row["recorded_at"])
        if (
            output in seen
            or not re.fullmatch(rf"{re.escape(case)}-{stem}-[1-9][0-9]*", output)
            or row.keys()
            != IDENTITY | RESULT | ATTRIBUTION | ({"corrected_in"} if corrected else set())
            or row["kind"] not in ("ihc", "ish")
            or not isinstance(row["code"], str)
            or not isinstance(row["name"], str)
            or type(row["revision"]) is not int
            or row["revision"] < 1
            or (addition and corrected != correction)
            or (
                corrected
                and not re.fullmatch(rf"{re.escape(case)}-R[1-9][0-9]*", row["corrected_in"])
            )
            or not isinstance(row["recorder"], str)
            or not row["recorder"]
            or recorded.tzinfo != UTC
            or recorded.isoformat(timespec="microseconds") != row["recorded_at"]
        ):
            raise ValueError
        choice = row["choice"]
        if choice is not None and (
            choice.keys() != {"code", "name", "revision"}
            or type(choice["revision"]) is not int
            or choice["revision"] < 1
            or not isinstance(choice["code"], str)
            or not isinstance(choice["name"], str)
        ):
            raise ValueError
        try:
            _validate(row)
        except ValidationError:
            raise ValueError from None
        seen.add(output)


@sensitive_variables()
def check_document(document):
    case = document["case"]["number"]
    letters = {part["designator"] for part in document["parts"]}
    _check_section(document, case, letters)
    amendment = document.get("amendment", {})
    addition = amendment.get("preserved") or document.get("addition", {})
    _check_section(addition, case, letters, addition=True)
    _check_section(amendment, case, letters, addition=True, correction=True)
    if "markers" in amendment:
        corrected, original = amendment["markers"][0], addition["markers"][0]
        if any(corrected[key] != original[key] for key in IDENTITY):
            raise ValueError


@sensitive_variables()
def _ids(values):
    return {
        int(value)
        for key, value in values.items()
        if key.startswith("marker:")
        and key.endswith(":choice")
        and isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,18}", value)
        and int(value) < 2**63
    }


@sensitive_variables()
def hold_choices(values):
    """Hold proposed catalog entries in parent key order before the case lock."""
    ids = _ids(values)
    if ids:
        parents = MarkerChoiceRevision.objects.filter(pk__in=ids).values_list(
            "choice_id", flat=True
        )
        share_lock(MarkerChoice, parents)


@sensitive_variables()
def _choice_list(values):
    ids = _ids(values)
    if not ids:
        return {}
    rows = MarkerChoiceRevision.objects.filter(pk__in=ids, is_active=True).select_related("choice")
    return {str(row.pk): row for row in rows}


def _option(row):
    return str(row.pk), f"{row.name} ({row.code}, revision {row.sequence})"


@sensitive_variables()
def _additional(target):
    amendment = target.get("amendment", {})
    addition = amendment.get("preserved") or target.get("addition", {})
    return amendment.get("markers", addition.get("markers", []))


@sensitive_variables()
def _entries(row):
    for leaf, label, limit in ATTRIBUTES:
        output = row["output"]
        yield f"marker:{output}:{leaf}", f"{label} ({output})", limit, leaf


@sensitive_variables()
def _conflicts(row, saved):
    """Check each independent pair against the new source without returning its values.

    An already validated pair can conflict only when one leaf was left to the source.
    Keep both leaves together so a proposed value can still support a proposed unit.
    """
    conflicts = set()
    for pair in (
        ("choice", "narrative"),
        ("intensity", "intensity_unit"),
        ("proportion", "proportion_unit"),
    ):
        edits = {
            leaf: saved[key] for leaf in pair if (key := f"marker:{row['output']}:{leaf}") in saved
        }
        if len(edits) != 1:
            continue
        if "choice" in edits:
            # Only the presence of a list result affects the wording requirement.
            edits["choice"] = edits["choice"] or None
        try:
            _validate(row | edits)
        except ValidationError:
            conflicts.update(edits)
    return conflicts


@sensitive_variables()
def fields(source, target, saved):
    """Offer an existing saved proposal only on its own output after retirement."""
    rows = [*source.get("markers", []), *_additional(target)]
    if not rows:
        return
    offered = tuple(_option(row) for row in offered_marker_choices())
    previous = _choice_list(saved)
    for row in rows:
        conflicts = _conflicts(row, saved) if saved else ()
        for key, label, limit, leaf in _entries(row):
            choices = ()
            if leaf == "choice":
                choices = offered
                prior = previous.get(saved.get(key))
                if prior and _option(prior) not in offered:
                    choices = (*offered, _option(prior))
            yield key, label, limit, leaf, choices, leaf in conflicts


@sensitive_variables()
def _choice(key, value, choices, previous):
    if not value:
        return None
    picked = choices.get(value)
    if not picked or (
        previous.get(key) != value
        and (not picked.choice.is_active or picked.choice.revision != picked.sequence)
    ):
        raise ValidationError({key: CHOICE_CHANGED})
    return choice_data(picked)


@sensitive_variables()
def _validate(row):
    try:
        marker_values.validate_frozen(
            has_choice=row["choice"] is not None,
            **{leaf: row[leaf] for leaf in RESULT - {"choice"}},
        )
    except ValidationError as exc:
        raise ValidationError(
            {f"marker:{row['output']}:{leaf}": errors for leaf, errors in exc.message_dict.items()}
        ) from None


@sensitive_variables()
def apply(corrected, target, values, previous):
    """Apply only the values explicitly selected, keeping quantity text exactly."""
    proposed, changes = {}, []
    additional = deepcopy(_additional(target))
    carry = "markers" in target.get("amendment", {})
    choices = _choice_list(values)
    for rows in (corrected.get("markers", []), additional):
        for row in rows:
            changed = False
            for key, label, limit, leaf in _entries(row):
                if key not in values:
                    continue
                value = checked_text(values.pop(key), key, limit, required=False)
                new = _choice(key, value, choices, previous) if leaf == "choice" else value
                if row[leaf] != new:
                    proposed[key] = value
                    changes.append(label)
                    row[leaf] = new
                    changed = True
            if changed:
                _validate(row)
                for key in ATTRIBUTION | {"corrected_in"}:
                    row.pop(key, None)
                if rows is additional:
                    carry = True
    if carry:
        corrected["amendment"] = {"markers": additional}
    return proposed, changes
