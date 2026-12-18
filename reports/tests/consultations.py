"""Synthetic consultation cases for real sign-out and database history checks."""

import pytest

from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from consultations.tests.test_intake import commit_checks
from histology.tests.helpers import accession_case
from reports.tests.conftest import part_ids
from signout.diagnosis import review_evidence, save_diagnosis
from signout.services import assign_case

LOCAL = "Example local wording."
REVISED = "Revised local wording."


def diagnose(case, signer, supervisor, *, parts=None):
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    return save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=parts or part_ids(case),
        text=LOCAL,
        expected_review=review_evidence(signer, case.pk),
    )


@pytest.fixture
def arrived(accessioner, consultation_args, lab):
    case = accession_case(actor=accessioner, **consultation_args())
    commit_checks()
    return case


@pytest.fixture
def ready(arrived, signer, supervisor):
    diagnose(arrived, signer, supervisor)
    return arrived
