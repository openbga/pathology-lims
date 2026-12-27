"""A clinical case with its tests, and their recorded and reviewed results, for the report tests.
Synthetic data only."""

from decimal import Decimal

import pytest

from clinical import reviews, services
from clinical.tests.conftest import case as case
from clinical.tests.conftest import clinical as clinical
from clinical.tests.conftest import clinical_args as clinical_args
from clinical.tests.conftest import count as count
from clinical.tests.conftest import make_test as make_test
from clinical.tests.conftest import protein as protein
from clinical.tests.conftest import recorder as recorder
from clinical.tests.conftest import reviewer as reviewer
from clinical.tests.conftest import serum as serum
from clinical.tests.conftest import urine as urine
from clinical.tests.test_orders import place
from clinical.tests.test_results import record

WHY = "Synthetic correction: a digit was left out."


def review(actor, order, result=1):
    return reviews.review_result(
        actor=actor, case_id=order.part.case_id, order_id=order.pk, result=result
    )


def cancel_with_result(actor, order):
    return services.cancel_order(
        actor=actor, case_id=order.part.case_id, order_id=order.pk, reason=WHY, result=1
    )


@pytest.fixture
def parts(case):
    return list(case.parts.order_by("sequence"))


@pytest.fixture
def ordered(accessioner, parts, count, protein, lab):
    """A count on specimen A and protein on specimen B, neither with a result."""
    return place(accessioner, parts[0], count) + place(accessioner, parts[1], protein)


@pytest.fixture
def ready(case, recorder, reviewer, ordered):
    """Both results recorded and reviewed."""
    record(recorder, ordered[0], Decimal("141.5"), "None", "")
    record(recorder, ordered[1], "Trace")
    for order in ordered:
        review(reviewer, order)
    return case
