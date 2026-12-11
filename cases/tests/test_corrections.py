"""Corrections of a case through the services: details, a part, a move to another patient and a
cancellation, each a record that keeps what it replaced. Synthetic data only."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from cases import corrections
from cases.models import Case, CaseCorrection, CorrectionKind, Part
from cases.selectors import case_records, readable_cases
from cases.services import accession_case, lock_case_parts
from cases.status import CANCELLED, status_of
from core.models import AuditEvent
from patients.models import Patient
from patients.services import create_patient

REASON = "The requisition was read wrongly at receipt."


@pytest.fixture
def case(accessioner, accession_args):
    args = accession_args()
    args["parts"][0]["container_label"] = "Invented Label One"
    return Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)


def details_of(case, **changes):
    details = {
        "site": case.site_id,
        "ordering_clinician": case.ordering_clinician_id,
        "submitter_reference": case.submitter_reference,
        "priority": case.priority_id,
        "collected_on": case.collected_on,
        "collected_time": case.collected_time,
        "received_at": case.received_at,
        "received_by": case.received_by_id,
        "received_via": case.received_via,
        "clinical_history": case.clinical_history,
        "clinical_diagnosis": case.clinical_diagnosis,
        "requisition_codes": case.requisition_codes,
    }
    details.update(changes)
    return details


def test_correcting_details_keeps_what_they_replaced(accessioner, case, stat):
    record = corrections.correct_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
        **details_of(case, priority=stat.pk, submitter_reference="REQ-2"),
    )
    assert record.kind == CorrectionKind.DETAILS
    assert set(record.fields) == {"priority", "submitter_reference"}
    assert record.before["priority_name"] == "Routine" and record.after["priority_name"] == "STAT"
    case.refresh_from_db()
    assert case.priority_id == stat.pk and case.revision == 2
    event = AuditEvent.objects.get(action="case.corrected")
    assert event.reason == REASON
    with pytest.raises(ValidationError):
        corrections.correct_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=1,
            expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
            reason=REASON,
            **details_of(case, submitter_reference="REQ-3"),
        )
    with pytest.raises(ValidationError):
        corrections.correct_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=case.revision,
            expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
            reason=REASON,
            **details_of(case),
        )


def test_a_new_collection_day_copies_the_age_again(accessioner, case):
    earlier = case.collected_on - timedelta(days=400)
    record = corrections.correct_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
        **details_of(case, collected_on=earlier),
    )
    assert "collected_on" in record.fields and "age_range" in record.fields
    assert record.previous_age_value == case.age_value
    case_after = Case.objects.get(pk=case.pk)
    assert case_after.collected_on == earlier and case_after.age_value is not None
    assert "Qq" not in str(record.before) and str(case.age_value) not in str(
        AuditEvent.objects.get(action="case.corrected").before.get("age_value", "")
    )


def test_the_database_refuses_a_day_or_patient_changed_without_a_record(case, female, supervisor):
    other = create_patient(actor=supervisor, sex=female, family_name="Zzother", given_names="Qq")
    for change in (
        lambda: Case.objects.filter(pk=case.pk).update(collected_on=date(2020, 1, 1)),
        lambda: Case.objects.filter(pk=case.pk).update(patient_id=other.pk),
        lambda: Case.objects.filter(pk=case.pk).update(sex_label="Other"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            change()


def test_correcting_a_part_keeps_the_label_it_replaced_out_of_the_history(
    accessioner, viewer_accessioner, case, excision
):
    part = Part.objects.get(case=case)
    with pytest.raises(PermissionDenied):
        corrections.correct_part(
            actor=accessioner,
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=part.revision,
            expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
            expected_case_revision=Case.objects.values_list("revision", flat=True).get(pk=case.pk),
            reason=REASON,
            container_label="Invented Label Two",
        )
    record = corrections.correct_part(
        actor=viewer_accessioner,
        case_id=case.pk,
        part_id=part.pk,
        expected_revision=part.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        expected_case_revision=Case.objects.values_list("revision", flat=True).get(pk=case.pk),
        reason=REASON,
        container_label="Invented Label Two",
        procedure=excision.pk,
    )
    assert record.previous_container_label == "Invented Label One"
    assert set(record.fields) == {"procedure", "container_label"}
    event = AuditEvent.objects.get(action="part.corrected")
    assert "Invented Label" not in str(event.before) + str(event.after)
    assert Part.objects.get(pk=part.pk).container_label == "Invented Label Two"


def test_moving_a_case_to_another_patient(supervisor, accessioner, case, female, patient):
    other = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzmoved",
        given_names="Qqmoved",
        birth_date=date(1980, 6, 1),
    )
    other = Patient.objects.get(pk=other.pk)
    with pytest.raises(PermissionDenied):
        corrections.move_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=case.revision,
            from_patient=patient.pk,
            from_revision=patient.revision,
            to_patient=other.pk,
            to_revision=other.revision,
            reason=REASON,
        )
    record = corrections.move_case(
        actor=supervisor,
        case_id=case.pk,
        expected_revision=case.revision,
        from_patient=patient.pk,
        from_revision=patient.revision,
        to_patient=other.pk,
        to_revision=other.revision,
        reason=REASON,
    )
    assert record.from_patient_id == patient.pk and record.to_patient_id == other.pk
    moved = Case.objects.get(pk=case.pk)
    assert moved.patient_id == other.pk and moved.age_value is not None
    for who in (patient, other):
        event = AuditEvent.objects.get(
            object_type="patients.patient",
            object_id=str(who.pk),
            action__startswith="patient.case_moved",
        )
        text = str(event.after)
        assert patient.number in text and other.number in text
        assert "Zz" not in text and "Qq" not in text
    case_event = AuditEvent.objects.get(action="case.moved")
    assert "Zz" not in str(case_event.before) + str(case_event.after)
    with pytest.raises(ValidationError):  # the page showed the patient before the move
        corrections.move_case(
            actor=supervisor,
            case_id=case.pk,
            expected_revision=case.revision,
            from_patient=patient.pk,
            from_revision=patient.revision,
            to_patient=other.pk,
            to_revision=other.revision,
            reason=REASON,
        )


def test_cancelling_takes_the_case_out_of_work(accessioner, supervisor, case):
    record = corrections.cancel_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
    )
    assert record.kind == CorrectionKind.CANCEL
    assert not readable_cases(accessioner).filter(pk=case.pk).exists()
    assert case_records(accessioner).filter(pk=case.pk).exists()
    assert status_of(accessioner, case.pk) == CANCELLED
    with pytest.raises(ValidationError), transaction.atomic():
        lock_case_parts(actor=supervisor, case_id=case.pk)
    with pytest.raises(ValidationError):
        corrections.cancel_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=case.revision + 1,
            expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
            reason=REASON,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Case.objects.filter(pk=case.pk).update(cancelled_at=None)


def test_a_correction_is_never_changed(accessioner, case, stat):
    record = corrections.correct_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
        **details_of(case, priority=stat.pk),
    )
    for sql in (
        "UPDATE cases_casecorrection SET reason = 'x' WHERE id = %s",
        "DELETE FROM cases_casecorrection WHERE id = %s",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, [record.pk])
    assert CaseCorrection.objects.filter(pk=record.pk, reason=REASON).exists()
