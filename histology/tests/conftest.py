"""Fixtures of the histology tests: the cases app's (accounts, reference rows, a patient) and a
case accessioned with two parts, plus the grossing roles."""

import pytest

from cases.tests.conftest import *  # noqa: F403 - the accession fixtures
from histology.services import gross_part
from histology.tests.helpers import accession_case


@pytest.fixture
def assistant(make_user):  # noqa: F405
    """A pathologists' assistant who may see patient information."""
    return make_user("assistant", "pathologists_assistant", grant=True)


@pytest.fixture
def plain_assistant(make_user):  # noqa: F405
    """A pathologists' assistant without patient information."""
    return make_user("assistant-plain", "pathologists_assistant")


@pytest.fixture
def case(accessioner, accession_args, punch, formalin):  # noqa: F405
    """A case of two parts, A and B, nothing grossed."""
    return accession_case(
        actor=accessioner,
        **accession_args(
            clinical_history="Lesion of the forearm, enlarging.",
            parts=[
                {"site_text": "Skin, left forearm", "procedure": punch, "fixative": formalin},
                {"site_text": "Skin, right shoulder", "procedure": punch, "fixative": formalin},
            ],
        ),
    )


@pytest.fixture
def parts(case):
    return list(case.parts.order_by("sequence"))


@pytest.fixture
def grossed(assistant, case, parts):
    """Part A grossed with two blocks (A1, A2); part B not grossed."""
    grossing, _blocks = gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[0].pk,
        description="Received in formalin, a skin punch 4 mm.",
        submission="entire",
        tissue_kept=False,
        blocks=["Bisected", "Remaining tissue"],
    )
    return grossing


@pytest.fixture
def demonstration_patient(supervisor, female):
    """An invented patient marked as a demonstration record, the way the demonstration seed
    records one (patients.services._record_patient is its only path)."""
    from django.db import transaction

    from patients.models import Patient
    from patients.services import _record_patient

    with transaction.atomic():
        patient_id = _record_patient(
            actor=supervisor,
            sex=female.pk,
            family_name="Zzdemofamily",
            identifiers=[],
            reason="Demonstration record for a test.",
            demonstration=True,
            confirm_duplicates=False,
            confirmation="",
        )
    return Patient.objects.get(pk=patient_id)


@pytest.fixture
def he(supervisor):
    """The routine stain, the catalog's default, with its first revision."""
    from catalog.services import create_stain

    return create_stain(
        actor=supervisor, code="HE", name="Hematoxylin and eosin", kind="routine", is_default=True
    )


@pytest.fixture
def pas(supervisor):
    from catalog.services import create_stain

    return create_stain(actor=supervisor, code="PAS", name="Periodic acid-Schiff", kind="special")
