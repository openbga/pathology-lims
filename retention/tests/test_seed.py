"""The demonstration's retention rules and hold, and a second run that adds nothing."""

import pytest
from django.core.management import call_command

from cases.seed import demo_cases
from retention.models import RetentionHold, RetentionRule
from retention.seed import DEMO_RULES, HELD, SOURCE
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_marks_its_rules_and_holds_one_case(
    demo_credentials,  # noqa: F811
):
    call_command("seed_demo", verbosity=0)
    rules = list(RetentionRule.objects.order_by("pk"))
    assert len(rules) == len(DEMO_RULES)
    assert {rule.source for rule in rules} == {SOURCE} and all(rule.is_active for rule in rules)
    held = demo_cases([HELD])[HELD]
    [hold] = RetentionHold.objects.all()
    assert hold.case_id == held.pk and hold.is_open
    call_command("seed_demo", verbosity=0)
    assert RetentionRule.objects.count() == len(DEMO_RULES)
    assert RetentionHold.objects.count() == 1
