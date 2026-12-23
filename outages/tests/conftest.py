"""Fixtures of the outage receipt tests: a paper log of three hours yesterday. Synthetic data."""

from datetime import timedelta

import pytest
from django.utils import timezone

from cases.services import accession_case
from cases.tests.conftest import *  # noqa: F403 - accounts, reference rows and accession_args
from outages import services
from outages.models import PaperReceipt


@pytest.fixture
def start():
    return (timezone.now() - timedelta(days=1)).replace(second=0, microsecond=0)


@pytest.fixture
def outage(accessioner, start):  # noqa: F405
    return services.open_outage(
        actor=accessioner, started_at=start, ended_at=start + timedelta(hours=3)
    )


@pytest.fixture
def enter(outage, accessioner, histotechnologist, start):  # noqa: F405
    """Enter a receipt the histotechnologist took in an hour into the log."""

    def make(number="T-001", actor=None, **changes):
        values = {
            "outage_id": outage.pk,
            "received_by": histotechnologist.pk,
            "received_at": start + timedelta(hours=1),
            **changes,
        }
        return services.enter_receipt(actor=actor or accessioner, number=number, **values)

    return make


@pytest.fixture
def case(accessioner, accession_args):  # noqa: F405
    return accession_case(actor=accessioner, **accession_args())


@pytest.fixture
def other_case(accessioner, accession_args):  # noqa: F405
    return accession_case(actor=accessioner, **accession_args())


@pytest.fixture
def act():
    """Run a service on a receipt or an outage as it now stands."""

    def run(service, actor, row, **values):
        row = type(row).objects.get(pk=row.pk)
        key = "receipt_id" if isinstance(row, PaperReceipt) else "outage_id"
        return service(actor=actor, **{key: row.pk, "expected_revision": row.revision, **values})

    return run
