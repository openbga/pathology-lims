"""The demonstration clinical case and its results. Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command

from accounts.models import User
from cases.models import Case
from clinical.models import ClinicalOrder, ClinicalResult, ClinicalResultReview
from clinical.seed import CASE
from clinical.selectors import offered_tests, results_to_review, waiting_orders


@pytest.mark.django_db
def test_the_demonstration_has_one_clinical_case_with_orders(monkeypatch, settings):
    monkeypatch.setenv("DEMO_PASSWORD", "invented-demo-password-417!")
    settings.DEBUG = True
    for _run in range(2):
        call_command("seed_demo", stdout=StringIO())
    case = Case.objects.get(case_type__code="CLIN")
    assert case.is_demonstration and case.submitter_reference == CASE
    orders = ClinicalOrder.objects.filter(part__case=case)
    assert {(o.part.designator, o.ordered["code"], o.cancelled_at is None) for o in orders} == {
        ("A", "GLU", True),
        ("B", "CBC", True),
        ("C", "UA", True),
        ("C", "URCX", False),
        ("D", "PT", True),
    }
    serum = case.parts.get(designator="A")
    assert [test.code for test in offered_tests(serum.pk)] == ["RUB-G"]
    results = ClinicalResult.objects.filter(order__in=orders)
    assert {(r.order.ordered["code"], r.sequence, r.recorded_by.username) for r in results} == {
        ("CBC", 1, "demo_histotechnologist"),
        ("CBC", 2, "demo_histotechnologist"),
        ("UA", 1, "demo_histotechnologist"),
        ("PT", 1, "demo_histotechnologist"),
    }
    waiting = waiting_orders(User.objects.get(username="demo_histotechnologist"))
    assert [order.ordered["code"] for order in waiting] == ["GLU"]
    time, ratio = results.get(order__test__code="PT").values.order_by("pk")
    assert (time.comparator, time.bound, time.number, time.not_given) == (">", 120, None, "")
    assert ratio.number is None and "above the limit" in ratio.not_given
    reviews = ClinicalResultReview.objects.all()
    assert {review.result.order.ordered["code"] for review in reviews} == {"UA", "PT"}
    assert {review.reviewed_by.username for review in reviews} == {"demo_supervisor"}
    to_review = results_to_review(reviews[0].reviewed_by)
    assert [(row.order.ordered["code"], row.sequence) for row in to_review] == [("CBC", 2)]
