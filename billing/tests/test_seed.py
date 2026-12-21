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
