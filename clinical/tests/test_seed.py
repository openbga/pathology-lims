"""The demonstration clinical cases and their results. Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command

from accounts.models import User
from cases.models import Case
from clinical.models import (
    ClinicalOrder,
    ClinicalResult,
    ClinicalResultReturn,
    ClinicalResultReview,
)
from clinical.seed import CASE, READY, seed_records
from clinical.selectors import offered_tests, results_to_review, waiting_orders
from reports.call_models import CallEntry
from reports.call_queue import Scope, outstanding_cases
from reports.clinical_queue import ready_to_sign


@pytest.mark.django_db
def test_the_demonstration_has_a_clinical_case_in_progress_and_one_ready_to_sign(
    monkeypatch, settings
):
    monkeypatch.setenv("DEMO_PASSWORD", "invented-demo-password-417!")
    settings.DEBUG = True
    for _run in range(2):
        call_command("seed_demo", stdout=StringIO())
    cases = Case.objects.filter(case_type__code="CLIN", is_demonstration=True)
    assert {case.submitter_reference for case in cases} == {CASE, READY} and len(cases) == 2
    ready = ready_to_sign(User.objects.get(username="demo_pathologist"))
    assert [case.submitter_reference for case in ready] == [READY]
    case = cases.get(submitter_reference=CASE)
    orders = ClinicalOrder.objects.filter(part__case=case)
    assert {(o.part.designator, o.ordered["code"], o.cancelled_at is None) for o in orders} == {
        ("A", "GLU", True),
        ("B", "CBC", True),
        ("C", "UA", True),
        ("C", "URCX", False),
        ("D", "PT", True),
        ("E", "RUB-G", True),
    }
    serum = case.parts.get(designator="A")
    assert [test.code for test in offered_tests(serum.pk)] == ["RUB-G"]
    results = ClinicalResult.objects.filter(order__in=orders)
    assert {(r.order.ordered["code"], r.sequence, r.recorded_by.username) for r in results} == {
        ("CBC", 1, "demo_histotechnologist"),
        ("CBC", 2, "demo_histotechnologist"),
        ("UA", 1, "demo_histotechnologist"),
        ("PT", 1, "demo_histotechnologist"),
        ("RUB-G", 1, "demo_histotechnologist"),
    }
    waiting = waiting_orders(User.objects.get(username="demo_histotechnologist"))
    assert {order.ordered["code"]: order.returned_at is not None for order in waiting} == {
        "GLU": False,
        "RUB-G": True,
    }
    returned = ClinicalResultReturn.objects.get(result__order__in=orders)
    assert returned.returned_by.username == "demo_supervisor" and returned.confirmed_at is None
    time, ratio = results.get(order__test__code="PT").values.order_by("pk")
    assert (time.comparator, time.bound, time.number, time.not_given) == (">", 120, None, "")
    assert ratio.number is None and "above the limit" in ratio.not_given
    reviews = ClinicalResultReview.objects.filter(result__order__in=orders)
    assert {review.result.order.ordered["code"] for review in reviews} == {"UA", "PT"}
    assert {review.reviewed_by.username for review in reviews} == {"demo_supervisor"}
    (flag,) = CallEntry.objects.exclude(clinical_result=None)
    assert (flag.case_id, flag.description) == (case.pk, "Prothrombin time (PT), specimen D")
    recorder = User.objects.get(username="demo_histotechnologist")
    assert flag.recorded_by == recorder and flag.clinical_result.order.ordered["code"] == "PT"
    waiting = outstanding_cases(recorder, Scope.CLINICAL)
    assert list(waiting.values_list("pk", flat=True)) == [case.pk]
    to_review = results_to_review(reviews[0].reviewed_by)
    assert [(row.order.ordered["code"], row.sequence) for row in to_review] == [("CBC", 2)]


@pytest.mark.django_db
def test_one_clinical_case_is_added_when_the_source_of_the_other_was_skipped(monkeypatch, settings):
    monkeypatch.setenv("DEMO_PASSWORD", "invented-demo-password-417!")
    settings.DEBUG = True

    def without_a_source(ctx):
        ctx.created["cases"].pop("DEMO-REQ-005")
        seed_records(ctx)

    monkeypatch.setattr("clinical.seed.seed_records", without_a_source)
    call_command("seed_demo", stdout=StringIO())
    cases = Case.objects.filter(case_type__code="CLIN", is_demonstration=True)
    assert [case.submitter_reference for case in cases] == [CASE]
