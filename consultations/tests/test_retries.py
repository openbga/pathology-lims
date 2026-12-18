"""An accession form names one complete submission, including attached files and issues."""

from datetime import timedelta, timezone
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, CaseNumberCounter
from cases.services import accession_receipt
from catalog.services import create_reason
from consultations.models import Consultation, ReceiptLine, SourceRevision
from core.models import AuditEvent
from custody.models import CustodyEvent
from patients.models import Patient
from requisitions.models import Deficiency, OralRequest

from .arrivals import DIAGNOSIS, REFERENCE, item
from .arrivals import consultation_args as consultation_args
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db


def test_one_patient_file_and_issue_even_on_retry(
    accessioner, supervisor, female, consultation_args, receiving_location, referring_pathologist
):
    reason = create_reason(actor=supervisor, code="EXAM", name="Example follow-up")
    file = inspect_bytes("synthetic.txt", b"Synthetic request")
    args = consultation_args(
        patient=None,
        new_patient={"sex": female, "family_name": "Zzsynthetic"},
        files=[file],
        deficiency={
            "part_sequence": 1,
            "reason_id": reason.pk,
            "reason_revision": reason.revision,
            "holding": True,
            "specimen_failure": False,
            "note": "  Two\r\nlines.  ",
        },
    )
    args["oral_requested_at"] = args["received_at"]
    patients = Patient.objects.count()
    receipt, created = accession_receipt(actor=accessioner, **args)
    commit_checks()
    assert created
    digest = SourceRevision.objects.get().submission_digest
    count = AuditEvent.objects.count()
    # Rebuild the same reviewed fields, with ids, reordered mapping keys and local time.
    retry = dict(
        args,
        client=args["client"].pk,
        site=args["site"].pk,
        priority=args["priority"].pk,
        case_type=args["case_type"].pk,
        ordering_clinician=referring_pathologist.pk,
        received_by=accessioner.pk,
        new_patient={"family_name": "Zzsynthetic", "sex": female.pk},
        oral_requested_at=args["received_at"].astimezone(timezone(timedelta(hours=2))),
        deficiency=dict(reversed(list(args["deficiency"].items()))) | {"note": "Two\nlines."},
        files=[inspect_bytes("request.txt", file.data)],
    )
    assert accession_receipt(actor=accessioner, **retry) == (receipt, False)
    for change in (
        {"files": [inspect_bytes("synthetic.txt", b"Changed example")]},
        {"oral_requested_at": args["received_at"] - timedelta(minutes=2)},
        {"deficiency": args["deficiency"] | {"holding": False}},
        {"new_patient": args["new_patient"] | {"family_name": "Zzchanged"}},
        {"files": []},
    ):
        with pytest.raises(ValidationError, match="different request"):
            accession_receipt(actor=accessioner, **(retry | change))
    # A successful submission remains the same after the original choices retire.
    receiving_location.revision += 1
    receiving_location.is_active = False
    receiving_location.save()
    referring_pathologist.is_active = False
    referring_pathologist.revision += 1
    referring_pathologist.save()
    assert accession_receipt(actor=accessioner, **args) == (receipt, False)
    assert AuditEvent.objects.count() == count
    assert SourceRevision.objects.get().submission_digest == digest
    assert Patient.objects.count() == patients + 1
    case = Case.objects.get()
    assert case.pk == receipt.pk and case.patient.family_name == "Zzsynthetic"
    issue = Deficiency.objects.get()
    assert issue.case == case and issue.part == case.parts.get() and issue.holding
    assert issue.note == "Two\nlines."
    assert OralRequest.objects.get().requested_at == args["received_at"]
    upload = Attachment.objects.get()
    assert upload.owner_id == str(case.pk) and upload.sha256 == file.sha256
    assert upload.original_name == "requisition.txt" and upload.blob.data == file.data
    assert CustodyEvent.objects.count() == ReceiptLine.objects.count() == 1
    history = str(list(AuditEvent.objects.values("before", "after", "reason")))
    assert "Zzsynthetic" not in history and digest not in history and file.name not in history


def test_id_cannot_be_reused_for_another_actor_route_or_edited_order(
    accessioner, supervisor, consultation_args, accession_args, other_clinic
):
    args = consultation_args(items=[item("a"), item("b", unmarked=True)])
    submission = args["submission_id"]
    receipt, created = accession_receipt(actor=accessioner, **args)
    assert created
    intake = args["consultation"]
    for changes in (
        {"submitter_reference": REFERENCE + "x"},
        {"consultation": intake | {"diagnosis": DIAGNOSIS.strip()}},
        {"consultation": intake | {"items": list(reversed(intake["items"]))}},
        {"consultation": intake | {"items": [item()]}},
        {"consultation": intake | {"items": [item("a", marking="B"), item("b", unmarked=True)]}},
        {"client": other_clinic},
        accession_args(submission_id=submission, client=args["client"], consultation=None),
    ):
        with pytest.raises(ValidationError):
            accession_receipt(actor=accessioner, **(args | changes))
    with pytest.raises(ValidationError):
        accession_receipt(actor=supervisor, **args)
    assert accession_receipt(actor=accessioner, **args) == (receipt, False)
    assert Case.objects.count() == Consultation.objects.count() == 1
    other = uuid4()
    ordinary, _ = accession_receipt(
        actor=accessioner, **accession_args(submission_id=other, client=args["client"])
    )
    with pytest.raises(ValidationError, match="different request"):
        accession_receipt(actor=accessioner, **(args | {"submission_id": other}))
    assert not Consultation.objects.filter(pk=ordinary.pk).exists()
    # No extra prohibition on repeating an external number on a separate order.
    repeated, created = accession_receipt(actor=accessioner, **(args | {"submission_id": uuid4()}))
    assert created and repeated.pk != receipt.pk and repeated.sequence == receipt.sequence + 1
    commit_checks()


def test_reject_malformed_submission_before_numbering(accessioner, consultation_args):
    for key in ("", 0, False, str(uuid4())):
        with pytest.raises(ValidationError):
            accession_receipt(actor=accessioner, **consultation_args(submission_id=key))
    assert not CaseNumberCounter.objects.exists()
