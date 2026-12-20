"""Synthetic cases with material, report signing and the reference lists' keeper."""

import pytest

from custody.tests.conftest import *  # noqa: F403


@pytest.fixture
def portal_user(make_user, clinic):  # noqa: F405
    """A client portal account of the case's own client organization."""
    return make_user("retention-portal", client=clinic)
