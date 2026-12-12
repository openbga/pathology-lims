"""Synthetic accession, material and signing fixtures shared by intake regression tests."""

import pytest

from catalog.services import create_reason
from clients.models import ClientContact
from emergency.tests.conftest import make_use  # noqa: F401 - synthetic emergency access
from reports.tests.conftest import *  # noqa: F403 - project case work fixtures


@pytest.fixture
def reason(supervisor):
    return create_reason(actor=supervisor, code="LEAK", name="Leaking container")


@pytest.fixture
def participant(clinic):
    return ClientContact.objects.create(
        client=clinic, name="Fictional Client Representative", phone="+000 555 0101"
    )
