import pytest

from histology.services import gross_part
from stations.tests.conftest import *  # noqa: F403


@pytest.fixture
def other_block(another_case, supervisor):  # noqa: F405
    _, blocks = gross_part(
        actor=supervisor,
        case_id=another_case.pk,
        part_id=another_case.parts.get().pk,
        description="Synthetic example.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example block"],
    )
    return blocks[0]
