"""The demonstration's outage, once."""

import pytest
from django.core.management import call_command

from outages.models import Outage, PaperReceipt
from outages.seed import RECEIPTS
from outages.selectors import UNRESOLVED, with_conflicts
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_has_a_conflict_and_an_unmatched_receipt(demo_credentials):  # noqa: F811
    for _ in range(2):
        call_command("seed_demo", verbosity=0)
        assert Outage.objects.count() == 1
        assert PaperReceipt.objects.count() == len(RECEIPTS)
        assert with_conflicts(PaperReceipt.objects.all()).filter(UNRESOLVED).count() == 3
