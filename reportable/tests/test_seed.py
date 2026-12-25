"""The demonstration's list of reportable tumors, once, and nothing queued until a visitor signs."""

import pytest
from django.core.management import call_command

from reportable.models import QueuedReport, ReportableList, ReportableRule
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_has_one_active_list(demo_credentials):  # noqa: F811
    for _ in range(2):
        call_command("seed_demo", verbosity=0)
        assert ReportableList.objects.get().is_active
        assert ReportableRule.objects.filter(is_active=True).count() == 5
    assert not QueuedReport.objects.exists()
