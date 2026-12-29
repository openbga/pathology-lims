"""Recording the result of an ordered clinical test, correcting it, and confirming one that was
returned.

Who: a staff account holding Can record clinical results (clinical.permissions), checked before
anything is locked and again on the account as the change holds it. Lock order as in
clinical.services: the acting account, the case FOR UPDATE, then the order.

A result is recorded whole: every number and every choice of the test as it was ordered. Only a
text can be left empty. A result below or above a limit is a Limit in place of the number. A field
whose result cannot be given is named in `not_given`, with one reason for all of them, and takes no
value. A correction is the next result of the order, with a reason, and names the
result it was typed over, so nobody replaces one they have not seen. A cancelled order, a
cancelled case and a rejected specimen take neither. A requisition hold stops the first result, not
the correction of one.

Signing the report closes the case, but a result can still be found wrong: a signed case takes the
correction of a result, and no first result. The report keeps the result as signed until a
pathologist amends it (reports.clinical_fields).

A result that a reviewer returned (clinical.reviews) is answered by its correction, or by someone
other than that reviewer who checked it and confirms it unchanged, with a reason. Both name the
return the person saw. Whoever confirms a result reviews it no more than whoever recorded it. A
requisition hold and a signed report stop neither answer.

Each result and each confirmation writes its audit event in the same transaction. The event names
the order and the fields a correction changed, never what they say: the results themselves are kept.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cases import stages
from cases.models import Case
from cases.services import lock_case_parts, refuse_closed
from catalog.clinical_models import DECIMALS_MAX, LIMIT_DIGITS, ResultKind
from catalog.reference_intervals import plain_zero
from catalog.services import _text, _whole
from core.audit import record_event
from external_systems.services import _held, _id, _reason
from reports.stage import SIGNED_OUT
from requisitions.status import holds, require_material

from .models import (
    REASON_MAX,
    TEXT_MAX,
    ClinicalOrder,
    ClinicalResult,
    ClinicalResultValue,
    Comparator,
)
from .permissions import require_recorder
from .services import ORDER_MISSING, _facts

CANCELLED = "This order was cancelled, so it takes no result."
HELD = "A requisition hold on this specimen or its case stops its results until it is resolved."
CHANGED = (
    "Someone recorded a result of this order after you opened it. Yours was not saved. Open the "
    "order again to compare them."
)
MOVED = (
    "This result was returned or confirmed after you opened it. Nothing was saved. Open the order "
    "again to read why."
)
CORRECTED = (
    "This result was corrected after you opened it, so it was not confirmed. Open the order again "
    "to see the latest result."
)
NOT_RETURNED = "This result does not wait for an answer. Nothing was changed."
OWN_RETURN = "You returned this result, so someone else confirms it. You can correct it."
NO_CHANGE = "Nothing changed. Change a value, or select Cancel."
NOT_FIELDS = "Give a result for the fields of this test."
NUMBER_MISSING = "Enter a number."
CHOICE_MISSING = "Choose from the list."
VALUE_NOT_GIVEN = "Leave this empty, or take it out of Results that cannot be given."
REASON_MISSING = "Say why these results cannot be given."
REASON_ALONE = "Choose the results that cannot be given, or leave this empty."
WHOLE_LIMIT = Decimal(10) ** (LIMIT_DIGITS - DECIMALS_MAX)


def field_name(line):
    """The name of a result field on the form, and in a refusal's errors."""
    return f"field_{line['id']}"


def on_hold(part):
    """Whether an open requisition hold covers this specimen, by itself or with its whole case."""
    return holds(part.case_id).filter(Q(part_id=part.pk) | Q(part=None)).exists()


def hold_case(actor, case_id, order_id):
    """Lock the case, then this order of it, for a result or its review. Returns the order and its
    latest result. A closed case is refused, unless its report is signed and the order has a
    result: then the change is a correction, or the review of one."""
    case, _parts = lock_case_parts(
        actor=actor, case_id=case_id, part_ids=[], open_only=False, clinical=True
    )
    order = (
        ClinicalOrder.objects.select_for_update(of=("self",))
        .select_related("part", "test_version")
        .filter(pk=order_id, part__case_id=case.pk)
        .first()
    )
    latest = order.results.order_by("-sequence").first() if order else None
    if case.status != SIGNED_OUT or latest is None:
        refuse_closed(Case.objects.filter(pk=case.pk))
    return order, latest


def places(count):
    if not count:
        return "Enter a whole number."
    return f"Enter a number with at most {count} decimal place{'' if count == 1 else 's'}."


@dataclass(frozen=True)
class Limit:
    """A result below or above a number: <5 or >200 as it is typed."""

    comparator: str
    number: Decimal


@dataclass(frozen=True)
class Said:
    """What one field of a result says, as ClinicalResultValue keeps it."""

    number: Decimal | None = None
    comparator: str = ""
    bound: Decimal | None = None
    text: str = ""
    not_given: str = ""

    @classmethod
    def of(cls, row):
        return cls(row.number, row.comparator, row.bound, row.text, row.not_given)


def _clean(line, value):
    """What one field with a result says."""
    if line["kind"] == ResultKind.NUMERIC:
        comparator = ""
        if isinstance(value, Limit):
            comparator, value = value.comparator, value.number
            if comparator not in Comparator.values:
                raise ValidationError(places(line["decimals"]))
        if value is None:
            raise ValidationError(NUMBER_MISSING)
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValidationError(places(line["decimals"]))
        value = plain_zero(value)
        if abs(value) >= WHOLE_LIMIT:
            raise ValidationError("Enter a number with at most 12 digits before the point.")
        if value != round(value, line["decimals"]):
            raise ValidationError(places(line["decimals"]))
        return Said(comparator=comparator, bound=value) if comparator else Said(number=value)
    if line["kind"] == ResultKind.CHOICE:
        if value not in line["choices"]:
            raise ValidationError(CHOICE_MISSING)
        return Said(text=value)
    value = _text("text", "" if value is None else value).strip()
    if len(value) > TEXT_MAX:
        raise ValidationError(f"Keep the text to {TEXT_MAX:,} characters.")
    return Said(text=value)


def _why_not(not_given, reason):
    """The one reason of the fields without a result, empty when every field has one."""
    reason = _text("not_given_reason", reason).strip()
    if not_given and not reason:
        raise ValidationError(REASON_MISSING)
    if reason and not not_given:
        raise ValidationError(REASON_ALONE)
    if len(reason) > REASON_MAX:
        raise ValidationError(f"Keep the reason to {REASON_MAX:,} characters.")
    return reason


def _values(lines, values, not_given, reason):
    """What every field says, by field id, or every refusal at once."""
    fields = {line["id"] for line in lines}
    if not isinstance(values, dict) or not {*values, *not_given} <= fields:
        raise ValidationError(NOT_FIELDS)
    cleaned, errors = {}, {}
    try:
        reason = _why_not(not_given, reason)
    except ValidationError as error:
        errors["not_given_reason"] = error.messages
    for line in lines:
        value = values.get(line["id"])
        try:
            if line["id"] not in not_given:
                cleaned[line["id"]] = _clean(line, value)
            elif value is None or value == "":
                cleaned[line["id"]] = Said(not_given=reason)
            else:
                raise ValidationError(VALUE_NOT_GIVEN)
        except ValidationError as error:
            errors[field_name(line)] = error.messages
    if errors:
        raise ValidationError(errors)
    if all(said == Said() for said in cleaned.values()):
        raise ValidationError("Enter a result.")
    return cleaned


@transaction.atomic
@stages.follow
def record_result(
    *,
    actor,
    case_id,
    order_id,
    expected,
    values,
    not_given=(),
    not_given_reason="",
    reason="",
    steps=0,
):
    """Record the result of an open order, or correct it. `values` gives each result field's id its
    Decimal, Limit, choice or text. `not_given` holds the ids of the fields whose result cannot be
    given, and `not_given_reason` why. `expected` is the sequence of the result the person saw: 0
    for none, and then no reason is taken. `steps` is how often that result had been returned or
    confirmed. Returns the result."""
    current = _held(actor, require_recorder)
    order_id = _id(order_id, ORDER_MISSING)
    if not _whole(expected) or expected < 0:
        raise ValidationError(CHANGED)
    order, latest = hold_case(current, case_id, order_id)
    if order is None:
        raise ValidationError(ORDER_MISSING)
    if order.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    require_material(case_id, [order.part_id])
    if expected != (latest.sequence if latest else 0):
        raise ValidationError(CHANGED)
    if latest is not None and steps != latest.steps:
        raise ValidationError(MOVED)
    if latest is None and on_hold(order.part):
        raise ValidationError(HELD)
    lines = order.ordered["fields"]
    cleaned = _values(lines, values, not_given, not_given_reason)
    changed = []
    if latest is not None:
        before = {row.field_id: Said.of(row) for row in latest.values.all()}
        changed = [line["code"] for line in lines if cleaned[line["id"]] != before[line["id"]]]
        if not changed:
            raise ValidationError(NO_CHANGE)
        reason = _reason(reason)
    elif reason:
        raise ValidationError({"reason": "Only a correction takes a reason."})
    result = ClinicalResult.objects.create(
        order=order,
        sequence=expected + 1,
        recorded_at=max(timezone.now(), latest.changed_at if latest else order.ordered_at),
        recorded_by=current,
        reason=reason,
    )
    ClinicalResultValue.objects.bulk_create(
        ClinicalResultValue(result=result, field_id=field, **vars(said))
        for field, said in cleaned.items()
    )
    facts = {**_facts(order, order.part), "order": order.pk, "result": result.sequence}
    if latest is None:
        record_event(actor=current, action="clinical_result.recorded", obj=result, after=facts)
    else:
        record_event(
            actor=current,
            action="clinical_result.corrected",
            obj=result,
            before={"result": latest.sequence},
            after={**facts, "changed": changed},
            reason=reason,
        )
    return result


def confirm_refusal(user, order, latest):
    """Why this person cannot confirm the order's latest result now, or None. The case and the
    specimen are the caller's to check."""
    if order.cancelled_at is not None:
        return CANCELLED
    waiting = latest.waiting_return if latest else None
    if waiting is None:
        return NOT_RETURNED
    if waiting.returned_by_id == user.pk:
        return OWN_RETURN
    return None


@transaction.atomic
@stages.follow
def confirm_result(*, actor, case_id, order_id, result, steps, reason):
    """Answer the return of an order's latest result: it was checked and stands. `result` is the
    sequence of the result the person saw and `steps` how often it had been returned or confirmed.
    Returns the ClinicalResultReturn."""
    current = _held(actor, require_recorder)
    order_id = _id(order_id, ORDER_MISSING)
    order, latest = hold_case(current, case_id, order_id)
    if order is None:
        raise ValidationError(ORDER_MISSING)
    if order.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    require_material(case_id, [order.part_id])
    if latest is not None and result != latest.sequence:
        raise ValidationError(CORRECTED)
    if latest is not None and steps != latest.steps:
        raise ValidationError(MOVED)
    refused = confirm_refusal(current, order, latest)
    if refused:
        raise ValidationError(refused)
    reason = _reason(reason)
    returned = latest.waiting_return
    returned.confirmed_at = max(timezone.now(), returned.returned_at)
    returned.confirmed_by = current
    returned.confirm_reason = reason
    returned.save(update_fields=["confirmed_at", "confirmed_by", "confirm_reason"])
    record_event(
        actor=current,
        action="clinical_result.confirmed",
        obj=latest,
        after={**_facts(order, order.part), "order": order.pk, "result": latest.sequence},
        reason=reason,
    )
    return returned
