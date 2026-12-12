"""Receiving-side contracts for patient facts used by label printing. Synthetic records only."""

import pytest
from django.core.exceptions import ValidationError

from core import access
from core.models import AccessKind
from histology.tests.helpers import accession_case
from labels.models import LabelIssue
from labels.services import issue_labels
from labels.tests.helpers import configure, selected
from labels.tests.test_services import pdf_text
from patients.services import update_patient

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("include_name", [False, True])
def test_patient_revision_only_changes_named_issuance(
    renderer, supervisor, assistant, case, patient, include_name
):
    configure(supervisor, include_name=include_name)
    args = selected(assistant, case)
    family = "Zzcorrected"
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name=family,
        reason="Spelling corrected.",
    )
    fresh = selected(assistant, case)
    if include_name:
        assert fresh["tokens"] != args["tokens"]
        with pytest.raises(ValidationError, match="changed"):
            issue_labels(**args)
        assert not access.noted(args["request"])
        assert not LabelIssue.objects.exists()
        args = fresh
    else:
        assert fresh["tokens"] == args["tokens"]

    expected = f"{case.number}-A"
    if include_name:
        expected += f" {family}, {patient.given_names}"
    assert " ".join(pdf_text(issue_labels(**args)).split()) == expected
    reads = access.noted(args["request"])
    if include_name:
        [read] = reads
        assert (read.kind, read.object_type, read.object_id, read.account_id) == (
            AccessKind.REVEALED,
            "patients.patient",
            str(patient.pk),
            assistant.pk,
        )
    else:
        assert not reads


@pytest.mark.parametrize(
    ("case_marked", "patient_marked"), [(False, False), (True, False), (False, True)]
)
def test_label_marks_demonstration_case_or_patient(
    renderer,
    supervisor,
    accessioner,
    accession_args,
    patient,
    demonstration_patient,
    plain_assistant,
    case_marked,
    patient_marked,
):
    case = accession_case(
        actor=accessioner,
        demonstration=case_marked,
        **accession_args(patient=demonstration_patient if patient_marked else patient),
    )
    configure(supervisor)
    args = selected(plain_assistant, case)
    expected = f"{case.number}-A" + (" DEMO" if case_marked or patient_marked else "")
    assert " ".join(pdf_text(issue_labels(**args)).split()) == expected
    assert not access.noted(args["request"])
