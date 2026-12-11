"""Fixtures of the sign-out tests: the histology fixtures (accounts by role, reference rows, a
patient, a case of two parts) and cases at the stages the lists group them by."""

import pytest

from histology.services import gross_part
from histology.tests.conftest import *  # noqa: F403 - the case and grossing fixtures
from histology.tests.helpers import accession_case


def gross_all(actor, case):
    """Gross every part of `case` with no block (examined grossly only): with no slide to wait
    for, the case is ready for review (histology.status)."""
    for part in case.parts.order_by("sequence"):
        gross_part(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            description="Received in formalin, examined grossly only.",
            submission="none",
            tissue_kept=True,
            blocks=[],
        )


@pytest.fixture
def pathologist_two(make_user):  # noqa: F405
    return make_user("patho-two", "pathologist")


@pytest.fixture
def viewer_pathologist(make_user):  # noqa: F405
    """A pathologist who holds Can view patient information."""
    return make_user("patho-viewer", "pathologist", grant=True)


@pytest.fixture
def ready_case(case, assistant):  # noqa: F405
    """The two-part case, both parts grossed with no block: Ready for review."""
    gross_all(assistant, case)
    return case


@pytest.fixture
def another_case(accessioner, accession_args, punch, formalin):  # noqa: F405
    """A second case of one part, nothing grossed: Accessioned (still in histology)."""
    return accession_case(
        actor=accessioner,
        **accession_args(
            parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
        ),
    )
