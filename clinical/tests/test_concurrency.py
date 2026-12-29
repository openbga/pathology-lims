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
from clinical import results, reviews, services
from clinical.models import (
    ClinicalOrder,
    ClinicalResult,
    ClinicalResultReturn,
    ClinicalResultReview,
)
from clinical.selectors import results_to_review
from clinical.tests.conftest import allow_results, allow_review
from clinical.tests.test_orders import WHY, cancel, place, retype
from clinical.tests.test_results import record
from clinical.tests.test_returns import confirm, correct, send_back
from clinical.tests.test_reviews import mark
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


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("correct", reviews.CHANGED),
        ("review", reviews.REVIEWED),
        ("cancel", reviews.CANCELLED),
        ("hold", reviews.HELD),
        ("reject", "A rejected part takes no new work"),
        ("cancel case", "This case is closed"),
    ],
)
def test_a_review_waits_and_decides_from_what_was_committed(
    accessioner, supervisor, recorder, reviewer, case, specimen, count, reason, first, expected
):
    (order,) = place(accessioner, specimen, count)
    record(recorder, order, Decimal(1), "None", "")
    issue = raised(accessioner, case, reason, specimen) if first == "reject" else None
    changes = {
        "correct": lambda: record(recorder, order, Decimal(2), "None", "", expected=1, why=WHY),
        "review": lambda: mark(reviewer, order, 1),
        "cancel": lambda: services.cancel_order(
            actor=accessioner, case_id=case.pk, order_id=order.pk, reason=WHY, result=1
        ),
        "hold": lambda: raised(accessioner, case, reason, specimen),
        "reject": lambda: decided(accessioner, issue, "reject", reviewed_material=True),
        "cancel case": lambda: issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY),
    }
    other = allow_review(fresh(supervisor))
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            changes[first]()
            review = worker.submit(in_thread(mark, other, order, 1))
            assert waits(review)
        assert expected in outcome(review)
    assert ClinicalResultReview.objects.count() == (1 if first == "review" else 0)


def test_a_correction_waits_for_a_review_and_needs_its_own(
    accessioner, recorder, reviewer, specimen, count
):
    (order,) = place(accessioner, specimen, count)
    record(recorder, order, Decimal(1), "None", "")
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            mark(reviewer, order, 1)
            correction = worker.submit(
                in_thread(
                    record, fresh(recorder), order, Decimal(2), "None", "", expected=1, why=WHY
                )
            )
            assert waits(correction)
        assert outcome(correction) == "saved"
    assert ClinicalResultReview.objects.get().result.sequence == 1
    assert [row.sequence for row in results_to_review(reviewer)] == [2]


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("return", "review", results.MOVED),
        ("return", "return again", results.MOVED),
        ("return", "correct", results.MOVED),
        ("review", "return again", reviews.REVIEWED),
        ("correct", "return again", reviews.CORRECTED),
        ("cancel case", "return again", "This case is closed"),
    ],
)
def test_a_return_and_what_races_it_decide_from_what_was_committed(
    accessioner, supervisor, recorder, reviewer, case, specimen, count, first, second, expected
):
    (order,) = place(accessioner, specimen, count)
    record(recorder, order, Decimal(1), "None", "")
    changes = {
        "return": lambda: send_back(reviewer, order),
        "review": lambda: mark(reviewer, order, 1),
        "correct": lambda: correct(recorder, order),
        "cancel case": lambda: issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY),
    }
    other = allow_results(allow_review(fresh(supervisor)))
    late = {"review": mark, "return again": send_back, "correct": correct}[second]
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            changes[first]()
            waiting = worker.submit(in_thread(late, other, order))
            assert waits(waiting)
        assert expected in outcome(waiting)
    assert ClinicalResultReturn.objects.count() == (first == "return")
    assert ClinicalResultReview.objects.count() == (first == "review")
    assert ClinicalResult.objects.count() == (2 if first == "correct" else 1)


@pytest.mark.parametrize("first", ["confirm", "correct"])
@pytest.mark.parametrize("second", ["confirm", "correct"])
def test_a_return_is_answered_once(
    accessioner, supervisor, recorder, reviewer, specimen, count, first, second
):
    (order,) = place(accessioner, specimen, count)
    record(recorder, order, Decimal(1), "None", "")
    send_back(reviewer, order)

    def answer(kind, actor):
        return confirm(actor, order) if kind == "confirm" else correct(actor, order, steps=1)

    other = allow_results(fresh(supervisor))
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            answer(first, recorder)
            late = worker.submit(in_thread(answer, second, other))
            assert waits(late)
        expected = {
            ("confirm", "confirm"): results.MOVED,
            ("confirm", "correct"): results.MOVED,
            ("correct", "confirm"): results.CORRECTED,
            ("correct", "correct"): results.CHANGED,
        }[first, second]
        assert expected in outcome(late)
    returned = ClinicalResultReturn.objects.get()
    assert (returned.confirmed_by == recorder) == (first == "confirm")
    assert ClinicalResult.objects.count() == (1 if first == "confirm" else 2)
