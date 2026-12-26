"""Orders against concurrent changes, on independent PostgreSQL connections: whichever commits
first, the other decides from what it committed. Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from cases.tests import issued
from cases.tests.test_corrections_concurrency import fresh, in_thread, waits
from catalog.clinical_tests import update_test
from clinical import results, services
from clinical.models import ClinicalOrder, ClinicalResult
from clinical.tests.conftest import allow_results
from clinical.tests.test_orders import WHY, cancel, place, retype
from clinical.tests.test_results import record
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db(transaction=True)


def outcome(future):
    try:
        future.result(timeout=20)
    except ValidationError as exc:
        return " ".join(exc.messages)
    return "saved"


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("order", "Glucose is already ordered"),
        ("retire", "Glucose is retired"),
        ("retype", "Glucose is not performed on Urine"),
        ("cancel case", "This case is closed"),
    ],
)
def test_an_order_waits_and_decides_from_what_was_committed(
    accessioner, supervisor, case, specimen, urine, glucose, first, expected
):
    changes = {
        "order": lambda: place(accessioner, specimen, glucose),
        "retire": lambda: update_test(
            actor=supervisor,
            test_id=glucose.pk,
            expected_revision=glucose.revision,
            reason=WHY,
            is_active=False,
        ),
        "retype": lambda: retype(accessioner, specimen, urine),
        "cancel case": lambda: issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY),
    }
    glucose.refresh_from_db()
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            changes[first]()
            order = worker.submit(in_thread(place, fresh(supervisor), specimen, glucose))
            assert waits(order)
        assert expected in outcome(order)
    assert ClinicalOrder.objects.count() == (1 if first == "order" else 0)


def test_a_type_correction_waits_for_an_order(accessioner, supervisor, specimen, urine, glucose):
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            place(accessioner, specimen, glucose)
            correction = worker.submit(in_thread(retype, fresh(supervisor), specimen, urine))
            assert waits(correction)
        assert "Cancel those orders first" in outcome(correction)


def test_an_order_waits_for_a_rejection(accessioner, supervisor, case, specimen, glucose, reason):
    issue = raised(accessioner, case, reason, specimen)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            decided(accessioner, issue, "reject")
            order = worker.submit(in_thread(place, fresh(supervisor), specimen, glucose))
            assert waits(order)
        assert "A rejected part takes no new work" in outcome(order)
    assert not ClinicalOrder.objects.exists()


def test_an_order_is_cancelled_once(accessioner, supervisor, specimen, glucose):
    (order,) = place(accessioner, specimen, glucose)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            cancel(accessioner, order)
            second = worker.submit(in_thread(cancel, fresh(supervisor), order))
            assert waits(second)
        assert services.ORDER_CANCELLED in outcome(second)
    order.refresh_from_db()
    assert order.cancelled_by == accessioner


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("record", results.CHANGED),
        ("cancel", results.CANCELLED),
        ("hold", results.HELD),
        ("cancel case", "This case is closed"),
    ],
)
def test_a_result_waits_and_decides_from_what_was_committed(
    accessioner, supervisor, recorder, case, specimen, count, reason, first, expected
):
    (order,) = place(accessioner, specimen, count)
    values = (Decimal(1), "None", "")
    changes = {
        "record": lambda: record(recorder, order, *values),
        "cancel": lambda: cancel(accessioner, order),
        "hold": lambda: raised(accessioner, case, reason, specimen),
        "cancel case": lambda: issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY),
    }
    other = allow_results(fresh(supervisor))
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            changes[first]()
            result = worker.submit(in_thread(record, other, order, *values))
            assert waits(result)
        assert expected in outcome(result)
    assert ClinicalResult.objects.count() == (1 if first == "record" else 0)


def test_a_cancellation_waits_for_a_result(accessioner, recorder, specimen, count):
    (order,) = place(accessioner, specimen, count)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            record(recorder, order, Decimal(1), "None", "")
            cancelled = worker.submit(in_thread(cancel, fresh(accessioner), order))
            assert waits(cancelled)
        assert services.RESULT_RECORDED in outcome(cancelled)
    order.refresh_from_db()
    assert order.cancelled_at is None
