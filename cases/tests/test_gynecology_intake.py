"""Accession-time gynecologic history, its route checks, and transaction boundaries."""

from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, Part
from cases.services import PartError, accession_receipt
from catalog.models import CaseKind, CaseType
from core.models import AuditEvent
from cytology import gynecology
from cytology.models import GynecologyHistory, GynecologyWorkflow, Workflow
from patients.models import Patient


@pytest.fixture
def gyn(db):
    return CaseType.objects.create(
        code="GYN-EXAMPLE",
        name="Example gynecologic cytology",
        kind=CaseKind.GYN_CYTOLOGY,
        prefix="G",
    )


def test_receipt_records_one_history_for_parts_in_order_and_retries(
    accessioner, accession_args, gyn
):
    args = accession_args(case_type=gyn, submission_id=uuid4())
    args["parts"].append({**args["parts"][0], "site_text": "Second synthetic source"})
    args["gynecology"] = {
        "last_menstrual_period": "Early last month, as reported",
        "biopsy": "Earlier biopsy reported",
        "adjunct_tests": "Example adjunct requested",
        "other_history": [{"label": "Other context", "value": ""}],
        "preparations": ["smear", "liquid_based"],
    }
    receipt, created = accession_receipt(actor=accessioner, **args)
    assert created is True
    assert receipt.number.startswith("G")
    assert GynecologyWorkflow.objects.filter(case_id=receipt.pk).exists()
    assert not Workflow.objects.filter(case_id=receipt.pk).exists()
    parts = list(Part.objects.filter(case_id=receipt.pk).order_by("sequence"))
    assert [part.designator for part in parts] == ["A", "B"]
    entry = GynecologyHistory.objects.get()
    assert entry.patient_id == args["patient"].pk
    assert entry.recorded_by_id == accessioner.pk
    assert entry.preparations == {str(parts[0].pk): "smear", str(parts[1].pk): "liquid_based"}
    assert entry.last_menstrual_period == args["gynecology"]["last_menstrual_period"]
    assert entry.prior_abnormal_reports == entry.treatment == ""
    assert entry.other_history == args["gynecology"]["other_history"]
    event = AuditEvent.objects.get(action="cytology.gynecology_recorded")
    assert {"patient", "patient_id"}.isdisjoint(event.after)
    assert event.after["biopsy"] == args["gynecology"]["biopsy"]
    assert accession_receipt(actor=accessioner, **{**args, "gynecology": {"preparations": []}}) == (
        receipt,
        False,
    )
    assert GynecologyHistory.objects.count() == 1
    assert AuditEvent.objects.filter(action="cytology.gynecology_recorded").count() == 1


def test_bare_gynecologic_receipt_does_not_query_history(accessioner, accession_args, gyn):
    with CaptureQueriesContext(connection) as queries:
        receipt, _ = accession_receipt(actor=accessioner, **accession_args(case_type=gyn))
    assert not any("cytology_gynecologyhistory" in query["sql"] for query in queries)
    assert GynecologyWorkflow.objects.filter(case_id=receipt.pk).exists()
    assert not GynecologyHistory.objects.exists()


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"preparations": "smear"},
        {"preparations": ["smear", "liquid_based"]},
        {"preparations": ["smear"], "patient": 1},
        {"preparations": ["smear"], "last_menstrual_period": 17},
        {"preparations": ["smear"], "other_history": [{"label": "", "value": "Example"}]},
    ],
)
def test_invalid_history_leaves_no_case(accessioner, accession_args, gyn, payload):
    with pytest.raises(ValidationError):
        accession_receipt(actor=accessioner, **accession_args(case_type=gyn, gynecology=payload))
    assert not Case.objects.exists()
    assert not GynecologyHistory.objects.exists()


def test_bad_preparation_identifies_its_part(accessioner, accession_args, gyn):
    args = accession_args(case_type=gyn, gynecology={"preparations": ["smear", []]})
    args["parts"] *= 2
    with pytest.raises(PartError) as error:
        accession_receipt(actor=accessioner, **args)
    assert error.value.index == 1
    assert "preparation" in error.value.message_dict
    assert not Case.objects.exists()


def test_route_and_access_rechecked(accessioner, accession_args, gyn, nongyn, billing):
    answers = {"preparations": ["smear"]}
    with pytest.raises(PermissionDenied):
        accession_receipt(actor=billing, **accession_args(case_type=gyn, gynecology=answers))
    with pytest.raises(ValidationError, match="require a gynecologic case type"):
        accession_receipt(actor=accessioner, **accession_args(case_type=nongyn, gynecology=answers))
    CaseType.objects.filter(pk=gyn.pk).update(kind=CaseKind.SURGICAL)
    with pytest.raises(ValidationError, match="case type changed"):
        accession_receipt(
            actor=accessioner,
            **accession_args(case_type=gyn, expected_gynecologic=True, gynecology=answers),
        )
    assert not Case.objects.exists()
    receipt, _ = accession_receipt(actor=accessioner, **accession_args(case_type=nongyn))
    assert Workflow.objects.filter(case_id=receipt.pk).exists()
    assert not GynecologyWorkflow.objects.exists()


def test_a_history_refusal_rolls_back_patient_number_parts_and_files(
    accessioner, accession_args, female, gyn, monkeypatch
):
    initial_patients = Patient.objects.count()
    initial_events = AuditEvent.objects.count()
    args = accession_args(
        case_type=gyn,
        patient=None,
        new_patient={"family_name": "Synthetic intake", "sex": female},
        files=[inspect_bytes("example.txt", b"Synthetic requisition")],
        gynecology={"preparations": ["smear"]},
    )
    with monkeypatch.context() as patch:
        patch.setattr(gynecology, "history_for_case", lambda *_args: None)
        with pytest.raises(ValidationError, match="history is unavailable"):
            accession_receipt(actor=accessioner, **args)
    assert Patient.objects.count() == initial_patients
    assert AuditEvent.objects.count() == initial_events
    assert not Part.objects.exists()
    assert not Attachment.objects.exists()
    assert not GynecologyWorkflow.objects.exists()
    assert not Case.objects.exists()
    receipt, _ = accession_receipt(actor=accessioner, **args)
    assert receipt.sequence == 1
    assert Attachment.objects.count() == 1
