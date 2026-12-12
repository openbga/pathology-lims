import pytest

from catalog.services import create_stain
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.services import gross_part
from stations.tests.conftest import *  # noqa: F403


@pytest.fixture
def required_stain(supervisor):  # noqa: F405
    return create_stain(
        actor=supervisor, code="ZZ1", name="Example one", kind="special", needs_control=True
    )


@pytest.fixture
def roster(case, another_case, material, supervisor, required_stain):  # noqa: F405
    """Two slides from one case, one from another, all on the same revision."""
    (slide,) = cut_slides(
        actor=supervisor,
        case_id=case.pk,
        kind="initial",
        cuts=[Cut(material.block.pk, 3, 1)],
        stain=required_stain.pk,
    )
    (direct,) = prepare_from_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first=2,
        count=1,
        kind="touch",
        stain=required_stain.pk,
    )
    _, blocks = gross_part(
        actor=supervisor,
        case_id=another_case.pk,
        part_id=another_case.parts.get().pk,
        description="Synthetic example.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example block"],
    )
    (other,) = cut_slides(
        actor=supervisor,
        case_id=another_case.pk,
        kind="initial",
        cuts=[Cut(blocks[0].pk, 1, 1)],
        stain=required_stain.pk,
    )
    return slide, direct, other
