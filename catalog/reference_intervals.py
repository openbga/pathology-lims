"""Adding and retiring the reference intervals of a numeric result field.

The software ships none: the laboratory enters its own. What an interval applies to, its limits and
its source never change once saved, so a correction retires the interval and adds another.

Two active intervals of a field are refused together when one patient could fit both: they share a
sex or one names none, and their age ranges overlap or one has none. The database refuses the same
pair (migration 0013).

Lock order: the acting account, the test FOR UPDATE, then the sex value FOR SHARE. Every change to
the test's fields takes the test first as well (catalog.clinical_tests).
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from core.audit import record_event
from jobs.locks import share_lock

from . import services
from .clinical_models import AGE_LIMITS, AgeUnit, ReferenceInterval, ResultField, ResultKind
from .clinical_tests import FIELD_CHANGED, _lock_test
from .models import SexValue

TEST_RETIRED = "This clinical test is retired. Restore it before changing its reference intervals."
FIELD_RETIRED = "This result field is retired. Restore it before adding a reference interval."
NOT_A_NUMBER = "Only a number has reference intervals."
ALREADY_RETIRED = "This reference interval is already retired."
NOT_FOUND = "Choose a reference interval of this test."
OVERLAPS = (
    "An active interval already covers some of these patients: {other}. Retire it first, or choose "
    "another sex or age range."
)
AGE_MESSAGES = {
    AgeUnit.DAYS: "Give days from 0 to 30, then use months.",
    AgeUnit.MONTHS: "Give months from 1 to 23, then use years.",
    AgeUnit.YEARS: "Give years from 1 to 150.",
}


def age_step(value, unit):
    """An age as a whole number that puts days before months and months before years. A year is
    twelve months. The database's catalog_age_step gives the same."""
    if value is None:
        return None
    return value if unit == AgeUnit.DAYS else 100 + value * (12 if unit == AgeUnit.YEARS else 1)


def _steps(interval):
    return (
        age_step(interval.age_from, interval.age_from_unit),
        age_step(interval.age_under, interval.age_under_unit),
    )


def overlap(one, other):
    """Whether one patient could fit both intervals of a field."""
    if None not in (one.sex_id, other.sex_id) and one.sex_id != other.sex_id:
        return False
    (start, end), (other_start, other_end) = _steps(one), _steps(other)
    return (end is None or (other_start or 0) < end) and (
        other_end is None or (start or 0) < other_end
    )


def check(interval):
    """Say beside each field what an interval lacks. The database checks the same."""
    errors = {}
    for name in ("age_from", "age_under"):
        value, unit = getattr(interval, name), getattr(interval, f"{name}_unit")
        if value is None and unit:
            errors[name] = "Give the age for this unit, or clear the unit."
        elif value is not None and unit not in AgeUnit.values:
            errors[f"{name}_unit"] = "Choose the unit of this age."
        elif value is not None and not AGE_LIMITS[unit][0] <= value <= AGE_LIMITS[unit][1]:
            errors[name] = AGE_MESSAGES[unit]
    if not errors:
        start, end = _steps(interval)
        if end is not None and end <= (start or 0):
            errors["age_under"] = "Give an age above the one it starts from."
    if interval.low is None and interval.high is None:
        errors["low"] = "Give a lower limit, an upper limit or both."
    elif None not in (interval.low, interval.high) and interval.low > interval.high:
        errors["high"] = "The upper limit cannot be below the lower limit."
    if errors:
        raise ValidationError(errors)


def of_test(test):
    """The test's intervals as its page lists them: active ones first, then by result field, sex
    and age."""
    rows = ReferenceInterval.objects.filter(result_field__test=test).select_related(
        "result_field", "unit", "sex"
    )
    return sorted(
        rows,
        key=lambda row: (
            not row.is_active,
            row.result_field.position,
            row.result_field_id,
            (row.sex.position, row.sex.name) if row.sex else (-1, ""),
            _steps(row)[0] or 0,
            row.pk,
        ),
    )


def _state(interval):
    """What the audit keeps, and the test's history shows: who the interval is for and its limits in
    words as they read now, with codes that never change."""
    return {
        "test": interval.result_field.test.code,
        "field": interval.result_field.code,
        "sex": interval.sex and interval.sex.code,
        "patients": interval.applies_to,
        "limits": interval.limits,
        "unit": interval.unit and f"{interval.unit.symbol} ({interval.unit.code})",
        "source": interval.source,
        "is_active": interval.is_active,
    }


def _open_test(test_id):
    test = _lock_test(test_id)
    if not test.is_active:
        raise ValidationError(TEST_RETIRED)
    return test


def _held_sex(value):
    """An active sex value under a shared lock. The one that means unknown is no group of
    patients: an interval for them is one that names no sex."""
    pk = services._record_id(SexValue, value)
    share_lock(SexValue, [pk])
    sex = SexValue.objects.filter(pk=pk).first()
    if sex is None or not sex.is_active or sex.means_unknown:
        raise ValidationError({"sex": "Choose an active sex value that does not mean unknown."})
    return sex


def plain_zero(value):
    """A limit with any zero as 0: PostgreSQL cannot read one with a huge exponent, and a negative
    zero would show its sign."""
    return Decimal(0) if value is not None and value.is_zero() else value


def _limit(name, value):
    if value is not None and not (isinstance(value, Decimal) and value.is_finite()):
        raise ValidationError({name: "Give the limit as a decimal number."})
    return plain_zero(value)


def _age(name, value):
    if value is not None and not services._whole(value):
        raise ValidationError({name: "Give the age as a whole number."})
    return value


@transaction.atomic
def add_interval(
    *,
    actor,
    field_id,
    expected_revision,
    source,
    sex=None,
    age_from=None,
    age_from_unit="",
    age_under=None,
    age_under_unit="",
    low=None,
    high=None,
    reason="",
):
    """Add an interval to an active numeric field, in the field's unit. `expected_revision` is the
    field's: limits typed beside one unit are never saved in another."""
    actor = services._held_keeper(actor)
    reason = services._optional_reason(reason)
    expected_revision = services._expected_revision(expected_revision)
    pk = field_id.pk if isinstance(field_id, ResultField) else field_id
    test_id = None
    if services._revision_id(pk):
        # A field never moves to another test, so this unlocked reading names the test to lock.
        test_id = ResultField.objects.filter(pk=pk).values_list("test_id", flat=True).first()
    if test_id is None:
        raise ValidationError(FIELD_CHANGED)
    test = _open_test(test_id)
    field = ResultField.objects.select_related("unit").get(pk=pk)
    if field.revision != expected_revision:
        raise ValidationError(FIELD_CHANGED)
    if not field.is_active:
        raise ValidationError(FIELD_RETIRED)
    if field.kind != ResultKind.NUMERIC:
        raise ValidationError(NOT_A_NUMBER)
    field.test = test
    interval = ReferenceInterval(
        result_field=field,
        unit=field.unit,
        sex=None if sex is None else _held_sex(sex),
        age_from=_age("age_from", age_from),
        age_from_unit=services._text("age_from_unit", age_from_unit),
        age_under=_age("age_under", age_under),
        age_under_unit=services._text("age_under_unit", age_under_unit),
        low=_limit("low", low),
        high=_limit("high", high),
        source=services._text("source", source).strip(),
    )
    check(interval)
    interval.full_clean()
    active = field.reference_intervals.filter(is_active=True).select_related("sex", "unit")
    for other in active.order_by("pk"):
        if overlap(interval, other):
            other.result_field = field
            raise ValidationError(OVERLAPS.format(other=other))
    interval.save()
    record_event(
        actor=actor,
        action="referenceinterval.created",
        obj=interval,
        after=_state(interval),
        reason=reason,
    )
    return interval


@transaction.atomic
def retire_interval(*, actor, interval_id, reason):
    """Retire an interval for good. It stays on the test's page and in its history."""
    actor = services._held_keeper(actor)
    reason = services._reason(reason)
    pk = interval_id.pk if isinstance(interval_id, ReferenceInterval) else interval_id
    rows = ReferenceInterval.objects.select_related("result_field__test", "unit", "sex")
    found = rows.filter(pk=pk).first() if services._revision_id(pk) else None
    if found is None:
        raise ValidationError(NOT_FOUND)
    _open_test(found.result_field.test_id)
    interval = rows.get(pk=pk)
    if not interval.is_active:
        raise ValidationError(ALREADY_RETIRED)
    before = _state(interval)
    interval.is_active = False
    interval.save(update_fields=["is_active"])
    record_event(
        actor=actor,
        action="referenceinterval.retired",
        obj=interval,
        before=before,
        after=_state(interval),
        reason=reason,
    )
    return interval
