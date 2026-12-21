"""The demonstration's bill-to and coverage details, and a second run that adds nothing."""

import pytest
from django.core.management import call_command

from billing.models import BillingDetails
from billing.seed import CLIENT_CASE, PAYER, PAYER_CASE
from cases.seed import demo_cases
from core.models import AuditEvent
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_bills_one_case_to_a_payer_and_one_to_its_client(
    demo_credentials,  # noqa: F811
):
    call_command("seed_demo", verbosity=0)
    cases = demo_cases([PAYER_CASE, CLIENT_CASE])
    payer = BillingDetails.objects.get(case=cases[PAYER_CASE])
    assert payer.bill_to == "payer" and payer.payer == PAYER
    assert payer.member_number.startswith("DEMO-") and payer.recorded_by.username == "demo_admin"
    client = BillingDetails.objects.get(case=cases[CLIENT_CASE])
    assert client.bill_to == "client" and client.recorded_by.username == "demo_billing"
    assert BillingDetails.objects.count() == 2
    call_command("seed_demo", verbosity=0)
    assert BillingDetails.objects.count() == 2
    assert AuditEvent.objects.filter(action="billingdetails.recorded").count() == 2


def test_the_demonstration_has_invented_charge_rules_and_lines_on_two_cases(
    demo_credentials,  # noqa: F811
):
    from billing.models import ChargeLine, ChargeRule, LineState
    from billing.seed import CHARGED_CASES

    call_command("seed_demo", verbosity=0)
    codes = set(ChargeRule.objects.values_list("code", flat=True))
    assert codes and all(code.startswith("DEMO-") for code in codes)
    cases = demo_cases(CHARGED_CASES)
    first, second = (cases[key] for key in CHARGED_CASES)
    reviewed = ChargeLine.objects.filter(case=first)
    assert reviewed.exists() and {line.state for line in reviewed} == {LineState.READY}
    assert {line.state for line in ChargeLine.objects.filter(case=second)} == {LineState.TO_REVIEW}
    count = ChargeLine.objects.count()
    call_command("seed_demo", verbosity=0)
    assert ChargeLine.objects.count() == count and ChargeRule.objects.count() == len(codes)
