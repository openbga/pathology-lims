"""Synthetic cases with material, report signing and archive boxes."""

from types import SimpleNamespace

import pytest

from custody.tests.conftest import *  # noqa: F403
from histology.models import Block, block_label, slide_label


@pytest.fixture
def portal_user(make_user, clinic):  # noqa: F405
    """A client portal account of the case's own client organization."""
    return make_user("archive-portal", client=clinic)


@pytest.fixture
def signed(slide_case, signer):  # noqa: F405
    """A signed-out one-part case with its block and its slide, and their identifiers."""
    case, slide = slide_case
    sign(signer, case)  # noqa: F405
    block = Block.objects.get(part__case=case)
    part = block.part
    return SimpleNamespace(
        case=case,
        block=block,
        slide=slide,
        block_id=block_label(case.number, part.designator, block.number),
        slide_id=slide_label(case.number, part.designator, block.number, slide.number),
    )


@pytest.fixture
def box(histotechnologist):  # noqa: F405
    from archive.services import create_box

    return create_box(
        actor=histotechnologist,
        code="box-001",
        room="Archive room A",
        cabinet="Block cabinet 1",
        drawer="Drawer 2",
    )


@pytest.fixture
def other_box(histotechnologist):  # noqa: F405
    from archive.services import create_box

    return create_box(
        actor=histotechnologist, code="BOX-002", room="Archive room B", cabinet="Cabinet 4"
    )
