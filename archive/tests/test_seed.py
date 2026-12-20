"""The demonstration's archive boxes and its retrieval request, and a second run that adds
nothing."""

import pytest
from django.core.management import call_command

from archive.models import Box, Filing, Loan, LoanItem
from archive.seed import DEMO_BOXES, REQUEST, REQUESTED_CASE
from cases.seed import demo_cases
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_adds_its_empty_boxes_and_one_request_once(demo_credentials):  # noqa: F811
    call_command("seed_demo", verbosity=0)
    assert list(Box.objects.order_by("code").values_list("code", "room", "cabinet", "drawer")) == (
        sorted(DEMO_BOXES)
    )
    assert not Filing.objects.exists()
    [loan] = Loan.objects.all()
    case = demo_cases([REQUESTED_CASE])[REQUESTED_CASE]
    assert (loan.case, loan.requester, loan.purpose) == (
        case,
        REQUEST["requester"],
        REQUEST["purpose"],
    )
    assert loan.case.is_demonstration and loan.authorized_at is None
    assert loan.requested_by.username == "demo_histotechnologist"
    assert not LoanItem.objects.exists()
    call_command("seed_demo", verbosity=0)
    assert Box.objects.count() == len(DEMO_BOXES) and Loan.objects.count() == 1
