"""The demonstration clinical case. Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command

from cases.models import Case
from clinical.models import ClinicalOrder
from clinical.seed import CASE
from clinical.selectors import offered_tests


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
    }
    serum = case.parts.get(designator="A")
    assert [test.code for test in offered_tests(serum.pk)] == ["RUB-G"]
