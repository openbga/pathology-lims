"""Validation shared by marker entry and corrections to frozen report text."""

import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables

from custody.material import valid_id

NARRATIVE_MAX = 4000
REASON_MAX = 1000
UNIT_MAX = 40
QUANTITY_MAX = 20
_DECIMAL = re.compile(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,6})?")
_SINGLE_LINE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


@sensitive_variables()
def _text(value, field, limit):
    if not isinstance(value, str) or "\0" in value or re.search(r"[\ud800-\udfff]", value):
        raise ValidationError({field: "Enter text."})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(value) > limit:
        raise ValidationError({field: f"Keep this to {limit} characters."})
    return value


@sensitive_variables()
def validate_reason(reason, *, required):
    reason = _text(reason, "reason", REASON_MAX)
    if required and not reason:
        raise ValidationError({"reason": "Give the reason for this change."})
    return reason


@sensitive_variables()
def validate_values(
    *,
    choice_revision_id=None,
    narrative="",
    intensity="",
    intensity_unit="",
    proportion="",
    proportion_unit="",
):
    """Keep exact decimal spellings. A list reference is resolved under the catalog lock."""
    if choice_revision_id is not None and not valid_id(choice_revision_id):
        raise ValidationError({"choice_revision_id": "Choose a result from the list."})
    values = validate_frozen(
        has_choice=choice_revision_id is not None,
        narrative=narrative,
        intensity=intensity,
        intensity_unit=intensity_unit,
        proportion=proportion,
        proportion_unit=proportion_unit,
    )
    return {"choice_revision_id": choice_revision_id, **values}


@sensitive_variables()
def validate_frozen(
    *, has_choice, narrative, intensity, intensity_unit, proportion, proportion_unit
):
    """Validate the five text leaves after a caller has verified the frozen choice."""
    if type(has_choice) is not bool:
        raise ValidationError({"choice": "Check the result choice."})
    narrative = _text(narrative, "narrative", NARRATIVE_MAX)
    if not has_choice and not narrative:
        raise ValidationError({"narrative": "Choose a result or enter wording for this marker."})
    values = {"narrative": narrative}
    for field, entered, unit in (
        ("intensity", intensity, intensity_unit),
        ("proportion", proportion, proportion_unit),
    ):
        unit_field = f"{field}_unit"
        entered = _text(entered, field, QUANTITY_MAX)
        unit = _text(unit, unit_field, UNIT_MAX)
        if entered and (not _DECIMAL.fullmatch(entered) or not Decimal(entered).is_finite()):
            raise ValidationError(
                {field: "Enter up to 12 digits before the decimal point and up to 6 after it."}
            )
        if unit and not entered:
            raise ValidationError({unit_field: "Enter a value for this unit."})
        if _SINGLE_LINE.search(unit):
            raise ValidationError({unit_field: "Enter the unit on one line."})
        values[field], values[unit_field] = entered, unit
    return values
