"""Synthetic cases (the histology and report fixtures), billing accounts with and without Can view
patient information, and a signed-out case with its part, block and slide."""

from types import SimpleNamespace

import pytest

from reports.tests.conftest import *  # noqa: F403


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


@pytest.fixture
def signed(slide_case, signer):  # noqa: F405
    """A signed-out one-part case (part A, block A1, slide A1-1 stained with H&E)."""
    from histology.models import Block

    case, slide = slide_case
    sign(signer, case)  # noqa: F405
    block = Block.objects.get(part__case=case)
    return SimpleNamespace(case=case, part=block.part, block=block, slide=slide)
