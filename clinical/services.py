"""Ordering clinical tests on the specimens of a clinical case, and cancelling an order. Their
results are recorded by clinical.results.

Who: the staff who accession cases (cases.permissions), checked before anything is locked and
again on the account as the change holds it. Lock order (cases.services): the acting account, the
tests FOR SHARE by id, so a change of one or its retirement waits, then the case FOR UPDATE and the
specimen, then the order. A closed case and a rejected specimen take no new order. A requisition
hold does not stop one: it records what the requisition asks for. An order that has a result is
cancelled only by someone who saw it: the result stays with the cancelled order.

Each order and each cancellation writes its audit event in the same transaction.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from cases import stages
from cases.models import ClinicalSpecimen
from cases.permissions import require_accessioner
from cases.services import lock_case_parts
from catalog.clinical_models import ClinicalTest
from catalog.clinical_tests import latest_version
from core.audit import record_event
from external_systems.services import _held, _id, _reason
from jobs.locks import share_lock
from requisitions.status import require_material

from .models import ClinicalOrder
from .selectors import accepts

TESTS_MISSING = "Choose at least one test."
TEST_MISSING = "Choose tests from the list."
TEST_RETIRED = "{test} is retired. Choose an active test."
TEST_EMPTY = "{test} has no result fields yet. Add them in Clinical tests before ordering it."
TYPE_REFUSED = "{test} is not performed on {type}."
ORDERED = "{test} is already ordered on this specimen."
SPECIMEN_MISSING = "Choose a specimen of a clinical case."
ORDER_MISSING = "Choose an order of this case."
ORDER_CANCELLED = "This order was cancelled already. Nothing was changed."
RESULT_RECORDED = (
    "A result of this test was recorded after you opened this page, so the order was not "
    "cancelled. Open the order again to decide."
)


def _facts(order, part):
    return {
        "case": part.case_id,
        "specimen": part.designator,
        "test": order.ordered["code"],
        "test_version": order.test_version.sequence,
    }


def _test_ids(tests):
    """The chosen tests' ids, each once."""
    if not isinstance(tests, (list, tuple, set, frozenset)):
        raise ValidationError({"tests": TEST_MISSING})
    ids = {_id(test, {"tests": TEST_MISSING}) for test in tests}
    if not ids:
        raise ValidationError({"tests": TESTS_MISSING})
    return ids


def _refusal(test, version, specimen_type, open_tests):
    """Why this test cannot be ordered on the specimen now, or None."""
    if not test.is_active:
        return TEST_RETIRED.format(test=test.name)
    if not version.data["test"]["fields"]:
        return TEST_EMPTY.format(test=test.name)
    if not accepts(version, specimen_type.pk):
        return TYPE_REFUSED.format(test=test.name, type=specimen_type.name)
    if test.pk in open_tests:
        return ORDERED.format(test=test.name)
    return None


@transaction.atomic
@stages.follow
def order_tests(*, actor, case_id, part_id, test_ids):
    """Order each test on specimen `part_id` of the case, at its current version: all of them, or
    none when one is refused. Returns the orders."""
    current = _held(actor, require_accessioner)
    test_ids = _test_ids(test_ids)
    share_lock(ClinicalTest, test_ids)
    tests = ClinicalTest.objects.in_bulk(test_ids)
    if len(tests) != len(test_ids):
        raise ValidationError({"tests": TEST_MISSING})
    _case, (part,) = lock_case_parts(
        actor=current, case_id=case_id, part_ids=[part_id], clinical=True
    )
    specimen = ClinicalSpecimen.objects.select_related("specimen_type").filter(pk=part.pk).first()
    if specimen is None:
        raise ValidationError(SPECIMEN_MISSING)
    require_material(part.case_id, [part.pk])
    open_tests = set(
        ClinicalOrder.objects.filter(part_id=part.pk, cancelled_at__isnull=True).values_list(
            "test_id", flat=True
        )
    )
    chosen = sorted(tests.values(), key=lambda test: (test.name.casefold(), test.pk))
    versions = {test.pk: latest_version(test) for test in chosen}
    refusals = [
        refusal
        for test in chosen
        if (refusal := _refusal(test, versions[test.pk], specimen.specimen_type, open_tests))
    ]
    if refusals:
        raise ValidationError({"tests": refusals})
    now, orders = timezone.now(), []
    for test in chosen:
        order = ClinicalOrder.objects.create(
            part_id=part.pk,
            test=test,
            test_version=versions[test.pk],
            ordered_at=now,
            ordered_by=current,
        )
        record_event(
            actor=current, action="clinical_order.placed", obj=order, after=_facts(order, part)
        )
        orders.append(order)
    return orders


@transaction.atomic
@stages.follow
def cancel_order(*, actor, case_id, order_id, reason, result=0):
    """Cancel an open order with a reason. It stays on the case's page. `result` is the sequence
    of the order's result that the person saw, 0 for none."""
    current = _held(actor, require_accessioner)
    reason = _reason(reason)
    order_id = _id(order_id, ORDER_MISSING)
    lock_case_parts(actor=current, case_id=case_id, part_ids=[], clinical=True)
    order = (
        ClinicalOrder.objects.select_for_update(of=("self",))
        .select_related("part", "test_version")
        .filter(pk=order_id, part__case_id=case_id)
        .first()
    )
    if order is None:
        raise ValidationError(ORDER_MISSING)
    if order.cancelled_at is not None:
        raise ValidationError(ORDER_CANCELLED)
    latest = order.results.order_by("-sequence").first()
    if result != (latest.sequence if latest else 0):
        raise ValidationError(RESULT_RECORDED)
    order.cancelled_at = max(timezone.now(), latest.recorded_at if latest else order.ordered_at)
    order.cancelled_by = current
    order.cancel_reason = reason
    order.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
    record_event(
        actor=current,
        action="clinical_order.cancelled",
        obj=order,
        before={**_facts(order, order.part), **({"result": result} if result else {})},
        after={"cancelled": True},
        reason=reason,
    )
    return order
