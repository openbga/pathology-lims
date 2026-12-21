"""Synthetic cases (the histology fixtures) and billing accounts with and without Can view patient
information."""

import pytest

from histology.tests.conftest import *  # noqa: F403


@pytest.fixture
def biller(make_user):  # noqa: F405
    """Billing staff without Can view patient information."""
    return make_user("biller", "billing")


@pytest.fixture
def viewer_biller(make_user):  # noqa: F405
    """Billing staff holding Can view patient information."""
    return make_user("biller-viewer", "billing", grant=True)


@pytest.fixture
def portal_user(make_user, clinic):  # noqa: F405
    return make_user("billing-portal", client=clinic)
