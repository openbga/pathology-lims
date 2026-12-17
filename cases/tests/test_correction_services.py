"""The rules of correcting, moving and cancelling a case (cases.corrections): who may, what is
refused and why, what each keeps and what it never holds. The basic paths are in
test_corrections.py. Synthetic data only."""

# ruff: noqa: F811 - the `case` fixture is imported from test_corrections and used as a parameter

import datetime
from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cases import status
from cases.models import Case, CaseCorrection, CorrectionKind, Part
from cases.selectors import case_records, readable_cases
from cases.services import accession_case, attach_files, lock_case_parts
from cases.status import CANCELLED, status_of
from cases.tests import issued
from cases.tests.test_corrections import REASON, case, details_of  # noqa: F401
from catalog.models import Priority
from clients.models import ClientSite, Clinician, ClinicianAffiliation
from core.models import AuditEvent
from patients.history import patient_history
from patients.models import Patient
from patients.services import (
    _record_patient,
    create_patient,
    set_patient_status,
    update_patient,
)

pytestmark = pytest.mark.django_db

KEEPERS = ["client_services", "supervisor", "admin"]
NOT_KEEPERS = ["billing", "pathologist", "histotechnologist"]


@pytest.fixture
def people(make_user, clinic):
    return {
        "client_services": make_user("cs-x", "client_services"),
        "supervisor": make_user("super-x", "supervisor"),
        "admin": make_user("admin-x", "admin"),
        "billing": make_user("billing-x", "billing"),
        "pathologist": make_user("path-x", "pathologist"),
        "histotechnologist": make_user("histo-x", "histotechnologist"),
        "pathologists_assistant": make_user("pa-x", "pathologists_assistant"),
        "portal": make_user("portal-x", client=clinic),
        "inactive": make_user("gone-x", "client_services", is_active=False),
        "role-less": make_user("noroles-x"),
    }


def fresh(case):
    return Case.objects.get(pk=case.pk)


def correct(actor, case, *, details=None, **service):
    """correct_case on the case as it stands, changing `details` (and any service argument)."""
    now = fresh(case)
    args = {
        "actor": actor,
        "case_id": now.pk,
        "expected_revision": now.revision,
        "expected_patient": now.patient_id,
        "reason": REASON,
    }
    args.update(service)
    return issued.correct_case(**args, **details_of(now, **(details or {})))


def correct_part(actor, case, part, **details):
    service = {
        key: details.pop(key)
        for key in (
            "case_id",
            "part_id",
            "expected_revision",
            "expected_case_revision",
            "expected_patient",
            "reason",
        )
        if key in details
    }
    now = fresh(case)
    args = {
        "actor": actor,
        "case_id": case.pk,
        "part_id": part.pk,
        "expected_revision": Part.objects.get(pk=part.pk).revision,
        "expected_case_revision": now.revision,
        "expected_patient": now.patient_id,
        "reason": REASON,
    }
    args.update(service)
    return issued.correct_part(**args, **details)


def cancel(actor, case, **service):
    args = {
        "actor": actor,
        "case_id": case.pk,
        "expected_revision": fresh(case).revision,
        "expected_patient": fresh(case).patient_id,
        "reason": REASON,
    }
    args.update(service)
    return issued.cancel_case(**args)


def move(actor, case, left, right, **service):
    args = {
        "actor": actor,
        "case_id": case.pk,
        "expected_revision": fresh(case).revision,
        "from_patient": left.pk,
        "from_revision": Patient.objects.get(pk=left.pk).revision,
        "to_patient": right.pk,
        "to_revision": Patient.objects.get(pk=right.pk).revision,
        "reason": REASON,
    }
    args.update(service)
    return issued.move_case(**args)


@pytest.fixture
def part(case):
    return Part.objects.get(case=case)


@pytest.fixture
def other_patient(supervisor, female):
    facts = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzmoved",
        given_names="Qqmoved",
        birth_date=date(1990, 6, 1),
    )
    return Patient.objects.get(pk=facts.pk)


def demonstration_patient(supervisor, sex):
    with transaction.atomic():
        patient_id = _record_patient(
            actor=supervisor,
            sex=sex.pk,
            family_name="Zzdemofamily",
            identifiers=[],
            reason="Demonstration record for a test.",
            demonstration=True,
            confirm_duplicates=False,
            confirmation="",
        )
    return Patient.objects.get(pk=patient_id)


def whole_history(*events):
    return " ".join(f"{event.before} {event.after} {event.reason}" for event in events)


# --- correct_case: who ------------------------------------------------------------------------


@pytest.mark.parametrize("role", KEEPERS)
def test_correct_case_is_open_to_client_services_supervisors_and_administrators(
    role,
    people,
    case,
):
    record = correct(people[role], case, details={"submitter_reference": f"REQ-{role}"})
    assert record.kind == CorrectionKind.DETAILS and record.recorded_by_id == people[role].pk
    assert fresh(case).submitter_reference == f"REQ-{role}"


@pytest.mark.parametrize(
    "who", [*NOT_KEEPERS, "pathologists_assistant", "portal", "inactive", "role-less"]
)
def test_correct_case_refuses_everyone_else(who, people, case):
    with pytest.raises(PermissionDenied):
        correct(people[who], case, details={"submitter_reference": "REQ-X"})
    assert not CaseCorrection.objects.exists() and fresh(case).revision == 1


# --- correct_case: typed boundaries -----------------------------------------------------------


@pytest.mark.parametrize(
    "service",
    [
        {"case_id": True},
        {"case_id": "1"},
        {"case_id": 0},
        {"case_id": None},
        {"case_id": 2**70},
        {"expected_revision": True},
        {"expected_revision": "1"},
        {"expected_revision": 1.0},
        {"expected_revision": None},
        {"expected_revision": 0},
        {"reason": 5},
        {"reason": ["x"]},
        {"reason": None},
        {"reason": "   "},
    ],
)
def test_correct_case_refuses_service_arguments_of_the_wrong_type(
    service,
    accessioner,
    case,
):
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"submitter_reference": "REQ-X"}, **service)


@pytest.mark.parametrize(
    "details",
    [
        {"priority": True},
        {"priority": "1"},
        {"priority": None},
        {"priority": 2**70},
        {"site": True},
        {"site": "1"},
        {"site": object()},
        {"ordering_clinician": True},
        {"ordering_clinician": 1.5},
        {"collected_on": "2024-01-01"},
        {"collected_on": datetime.datetime(2024, 1, 1, 12, 0)},
        {"collected_on": None},
        {"collected_on": 20240101},
        {"collected_time": datetime.datetime(2024, 1, 1, 9, 0)},
        {"collected_time": "09:00"},
        {"collected_time": datetime.time(9, 0, tzinfo=datetime.UTC)},
        {"received_at": datetime.datetime(2024, 1, 1, 12, 0)},
        {"received_at": date(2024, 1, 1)},
        {"received_at": "2024-01-01T12:00:00Z"},
        {"received_by": True},
        {"received_by": None},
        {"received_by": 2**70},
        {"received_via": 5},
        {"received_via": "pigeon"},
        {"submitter_reference": 5},
        {"clinical_history": b"bytes"},
        {"clinical_diagnosis": ["x"]},
        {"requisition_codes": 7},
        {"unknown_detail": "x"},
    ],
)
def test_correct_case_refuses_typed_details_of_the_wrong_kind_as_validation_errors(
    details,
    accessioner,
    case,
):
    with pytest.raises(ValidationError):
        correct(accessioner, case, details=details)
    assert fresh(case).revision == 1


def test_correct_case_refuses_a_missing_receipt_as_a_validation_error(accessioner, case):
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"received_at": None})


def test_correct_case_refuses_a_record_of_another_kind_named_by_its_id(
    accessioner,
    case,
    clinic,
):
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"site": clinic})


def test_the_reason_is_required_and_limited_to_2000_characters(accessioner, case):
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"submitter_reference": "A"}, reason="")
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"submitter_reference": "A"}, reason="x" * 2001)
    record = correct(accessioner, case, details={"submitter_reference": "A"}, reason="x" * 2000)
    assert record.reason == "x" * 2000


# --- correct_case: what is refused -----------------------------------------------------------


def test_a_stale_revision_is_refused(accessioner, case):
    with pytest.raises(ValidationError):
        correct(
            accessioner,
            case,
            details={"submitter_reference": "A"},
            expected_revision=fresh(case).revision + 1,
        )
    correct(accessioner, case, details={"submitter_reference": "A"})
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"submitter_reference": "B"}, expected_revision=1)


def test_a_correction_that_changes_nothing_is_refused(accessioner, case):
    with pytest.raises(ValidationError):
        correct(accessioner, case)
    assert not CaseCorrection.objects.exists() and fresh(case).revision == 1


def test_a_newly_chosen_retired_priority_is_refused_but_a_kept_one_is_accepted(
    accessioner,
    case,
    stat,
):
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=20)
    correct(accessioner, case, details={"priority": urgent.pk})  # through the service
    Priority.objects.filter(pk=stat.pk).update(is_active=False)
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"priority": stat.pk})
    assert "priority" in caught.value.message_dict
    Priority.objects.filter(pk=urgent.pk).update(is_active=False)
    record = correct(accessioner, case, details={"submitter_reference": "REQ-KEEP"})
    assert set(record.fields) == {"submitter_reference"}
    assert fresh(case).priority_id == urgent.pk


def test_a_newly_chosen_retired_site_is_refused_but_a_kept_one_is_accepted(
    accessioner,
    case,
    clinic,
    clinic_site,
):
    other = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")
    correct(accessioner, case, details={"site": clinic_site.pk})  # through the service
    ClientSite.objects.filter(pk=other.pk).update(is_active=False)
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"site": other.pk})
    assert "site" in caught.value.message_dict
    ClientSite.objects.filter(pk=clinic_site.pk).update(is_active=False)
    record = correct(accessioner, case, details={"submitter_reference": "REQ-KEEP"})
    assert set(record.fields) == {"submitter_reference"}
    assert fresh(case).site_id == clinic_site.pk


def test_a_newly_chosen_retired_clinician_is_refused_but_a_kept_one_is_accepted(
    accessioner,
    case,
    clinic,
    clinician,
):
    other = Clinician.objects.create(family_name="Zzretired", given_names="Qqretired")
    ClinicianAffiliation.objects.create(clinician=other, client=clinic)
    correct(accessioner, case, details={"ordering_clinician": clinician.pk})  # the service
    Clinician.objects.filter(pk=other.pk).update(is_active=False)
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"ordering_clinician": other.pk})
    assert "ordering_clinician" in caught.value.message_dict
    Clinician.objects.filter(pk=clinician.pk).update(is_active=False)
    record = correct(accessioner, case, details={"submitter_reference": "REQ-KEEP"})
    assert set(record.fields) == {"submitter_reference"}
    assert fresh(case).ordering_clinician_id == clinician.pk


def test_a_site_of_another_organization_is_refused(accessioner, case, other_clinic):
    foreign = ClientSite.objects.create(client=other_clinic, code="FAR", name="Far office")
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"site": foreign.pk})
    assert "site" in caught.value.message_dict


def test_a_clinician_who_is_not_affiliated_is_refused(
    accessioner,
    case,
    other_clinic,
):
    stranger = Clinician.objects.create(family_name="Zzstranger", given_names="Qqstranger")
    elsewhere = Clinician.objects.create(family_name="Zzelsewhere", given_names="Qqelsewhere")
    ClinicianAffiliation.objects.create(clinician=elsewhere, client=other_clinic)
    for chosen in (stranger, elsewhere):
        with pytest.raises(ValidationError) as caught:
            correct(accessioner, case, details={"ordering_clinician": chosen.pk})
        assert "ordering_clinician" in caught.value.message_dict


def test_a_receiver_without_a_role_is_refused(accessioner, case, make_user, clinic):
    for receiver in (make_user("norole"), make_user("portal-receiver", client=clinic)):
        with pytest.raises(ValidationError) as caught:
            correct(accessioner, case, details={"received_by": receiver.pk})
        assert "received_by" in caught.value.message_dict
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"received_by": 2**40})


def test_a_receiver_with_a_role_is_accepted(accessioner, case, histotechnologist):
    record = correct(accessioner, case, details={"received_by": histotechnologist.pk})
    assert record.fields == ["received_by"]
    assert record.after["received_by_name"] == histotechnologist.username
    assert fresh(case).received_by_id == histotechnologist.pk


def test_collection_after_receipt_is_refused(accessioner, case):
    received = timezone.now() - timedelta(days=3)
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"received_at": received})
    assert "collected_on" in caught.value.message_dict


def test_receipt_in_the_future_is_refused(accessioner, case):
    with pytest.raises(ValidationError) as caught:
        correct(accessioner, case, details={"received_at": timezone.now() + timedelta(hours=2)})
    assert "received_at" in caught.value.message_dict


def test_a_corrected_collection_day_copies_the_patients_sex_and_age_again(
    accessioner,
    supervisor,
    case,
    patient,
    female,
):
    before = fresh(case)
    assert before.age_value is not None
    earlier = before.collected_on - timedelta(days=800)
    record = correct(accessioner, case, details={"collected_on": earlier})
    after = fresh(case)
    assert after.collected_on == earlier
    assert after.sex_label == "Female" and after.sex_at_collection_id == female.pk
    assert after.age_range_upper_years == before.age_range_upper_years - (
        before.collected_on.year - earlier.year
    )
    assert after.age_value is not None and after.age_value != before.age_value
    assert set(record.fields) == {"collected_on", "sex_label", "age_range"}
    assert (record.previous_age_value, record.previous_age_unit) == (
        before.age_value,
        before.age_unit,
    )
    event = AuditEvent.objects.get(action="case.corrected")
    for held in (record.before, record.after, event.before, event.after):
        assert "age_value" not in held and "age_unit" not in held
        assert "previous_age_value" not in held
    assert str(before.age_value) not in str({**event.before, **event.after}.get("age_range", ""))


def test_a_corrected_collection_day_takes_the_patients_sex_as_it_is_now(
    accessioner,
    supervisor,
    case,
    patient,
    unknown_sex,
):
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=Patient.objects.get(pk=patient.pk).revision,
        reason=REASON,
        sex=unknown_sex,
    )
    earlier = fresh(case).collected_on - timedelta(days=10)
    correct(accessioner, case, details={"collected_on": earlier})
    after = fresh(case)
    assert after.sex_at_collection_id == unknown_sex.pk and after.sex_label == "Unknown"


def test_the_audit_event_names_the_clinician_by_id_only(
    accessioner,
    case,
    clinic,
    clinician,
):
    other = Clinician.objects.create(family_name="Zzdoctorfamily", given_names="Qqdoctorgiven")
    ClinicianAffiliation.objects.create(clinician=other, client=clinic)
    correct(accessioner, case, details={"ordering_clinician": clinician.pk})  # the service
    record = correct(accessioner, case, details={"ordering_clinician": other.pk})
    event = AuditEvent.objects.get(action="case.corrected", after__correction=record.pk)
    assert record.before["ordering_clinician"] == clinician.pk
    assert record.after["ordering_clinician"] == other.pk
    assert event.after["ordering_clinician"] == other.pk
    text = f"{record.before} {record.after} {event.before} {event.after}"
    for name in ("Zzdoctorfamily", "Qqdoctorgiven", "Examplar", "Rowan"):
        assert name not in text


# --- correct_part -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["client_services", "supervisor", "admin"])
def test_correct_part_is_open_to_the_keepers(role, people, case, part):
    record = correct_part(people[role], case, part, site_text=f"Skin, {role}")
    assert record.kind == CorrectionKind.PART and record.part_id == part.pk
    assert Part.objects.get(pk=part.pk).site_text == f"Skin, {role}"


@pytest.mark.parametrize(
    "who", [*NOT_KEEPERS, "pathologists_assistant", "portal", "inactive", "role-less"]
)
def test_correct_part_refuses_everyone_else(who, people, case, part):
    with pytest.raises(PermissionDenied):
        correct_part(people[who], case, part, site_text="Skin, elsewhere")
    assert not CaseCorrection.objects.exists()


def test_a_label_is_given_only_by_a_holder_of_patient_information(
    people,
    viewer_accessioner,
    case,
    part,
):
    for who in ("client_services", "admin"):
        with pytest.raises(PermissionDenied):
            correct_part(people[who], case, part, container_label="Invented Label Two")
    record = correct_part(viewer_accessioner, case, part, container_label="Invented Label Two")
    assert record.previous_container_label == "Invented Label One"
    assert record.fields == ["container_label"]
    event = AuditEvent.objects.get(action="part.corrected")
    text = f"{event.before} {event.after} {record.before} {record.after}"
    assert "Invented Label" not in text
    assert Part.objects.get(pk=part.pk).container_label == "Invented Label Two"
    # The same label again changes nothing.
    with pytest.raises(ValidationError):
        correct_part(viewer_accessioner, case, part, container_label="Invented Label Two")


def test_a_retired_procedure_is_refused_when_newly_chosen_and_a_kept_one_is_accepted(
    accessioner,
    case,
    part,
    excision,
    punch,
):
    excision.is_active = False
    excision.save()
    with pytest.raises(ValidationError) as caught:
        correct_part(accessioner, case, part, procedure=excision.pk)
    assert "procedure" in caught.value.message_dict
    punch.is_active = False
    punch.save()
    record = correct_part(accessioner, case, part, site_text="Skin, right shin")
    assert record.fields == ["site_text"]


def test_the_removed_and_fixed_time_rules(accessioner, case, part):
    received = fresh(case).received_at
    for changes, name in (
        ({"removed_at": received + timedelta(minutes=1)}, "removed_at"),
        ({"removed_at": received - timedelta(days=3)}, "removed_at"),
        ({"fixed_at": timezone.now() + timedelta(hours=1)}, "fixed_at"),
        ({"removed_at": received, "fixed_at": received - timedelta(minutes=1)}, "fixed_at"),
        ({"removed_at": datetime.datetime(2024, 1, 1, 9, 0)}, "removed_at"),
        ({"fixed_at": "2024-01-01"}, "fixed_at"),
    ):
        with pytest.raises(ValidationError) as caught:
            correct_part(accessioner, case, part, **changes)
        assert name in caught.value.message_dict
    record = correct_part(
        accessioner,
        case,
        part,
        removed_at=received,
        fixed_at=received + timedelta(minutes=10),
    )
    assert set(record.fields) == {"removed_at", "fixed_at"}
    assert Part.objects.get(pk=part.pk).fixed_at == received + timedelta(minutes=10)


def test_a_part_of_another_case_is_refused(accessioner, case, part, accession_args):
    other = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    foreign = Part.objects.get(case=other)
    with pytest.raises(ValidationError) as caught:
        correct_part(accessioner, case, foreign, site_text="Skin, elsewhere")
    assert "parts" in caught.value.message_dict
    assert Part.objects.get(pk=foreign.pk).site_text == "Skin, left forearm"


def test_a_stale_part_revision_and_a_change_of_nothing_are_refused(
    accessioner,
    case,
    part,
):
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, site_text="Skin, B", expected_revision=2)
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, site_text=part.site_text)
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part)
    correct_part(accessioner, case, part, site_text="Skin, B")
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, site_text="Skin, C", expected_revision=1)


@pytest.mark.parametrize(
    "service",
    [
        {"reason": ""},
        {"reason": "x" * 2001},
        {"reason": 5},
        {"expected_revision": True},
        {"part_id": True},
        {"case_id": "1"},
        {"pieces": "3"},
        {"containers": True},
        {"laterality": 5},
        {"procedure": True},
        {"unknown_detail": "x"},
    ],
)
def test_correct_part_refuses_typed_boundaries_as_validation_errors(
    service,
    accessioner,
    case,
    part,
):
    changes = {"site_text": "Skin, B", **service}
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, **changes)


# --- cancel_case -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", KEEPERS)
def test_cancel_case_is_open_to_the_keepers(role, people, case):
    record = cancel(people[role], case)
    assert record.kind == CorrectionKind.CANCEL
    assert fresh(case).cancelled_at is not None


@pytest.mark.parametrize(
    "who", [*NOT_KEEPERS, "pathologists_assistant", "portal", "inactive", "role-less"]
)
def test_cancel_case_refuses_everyone_else(who, people, case):
    with pytest.raises(PermissionDenied):
        cancel(people[who], case)
    assert fresh(case).cancelled_at is None


def test_cancelling_needs_a_reason_and_the_current_revision(accessioner, case):
    for service in ({"reason": ""}, {"reason": "x" * 2001}, {"reason": None}):
        with pytest.raises(ValidationError):
            cancel(accessioner, case, **service)
    with pytest.raises(ValidationError):
        cancel(accessioner, case, expected_revision=2)
    with pytest.raises(ValidationError):
        cancel(accessioner, case, expected_revision=True)
    assert fresh(case).cancelled_at is None and not CaseCorrection.objects.exists()


def test_a_cancelled_case_takes_no_correction_move_or_second_cancellation(
    accessioner,
    supervisor,
    case,
    part,
    other_patient,
    patient,
    stat,
):
    cancel(accessioner, case)
    again = fresh(case)
    assert again.revision == 2 and again.cancelled_at is not None
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"priority": stat.pk})
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, site_text="Skin, B")
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient)
    with pytest.raises(ValidationError):
        cancel(accessioner, case)
    assert CaseCorrection.objects.count() == 1
    assert fresh(case).patient_id == patient.pk


def test_a_cancelled_case_leaves_the_lists_of_work_but_stays_a_record(
    accessioner,
    supervisor,
    case,
    accession_args,
):
    cancel(accessioner, case)
    assert not readable_cases(accessioner).filter(pk=case.pk).exists()
    assert not readable_cases(supervisor).filter(pk=case.pk).exists()
    assert case_records(accessioner).filter(pk=case.pk).exists()
    assert status_of(accessioner, case.pk) == CANCELLED
    assert status_of(accessioner, case) == CANCELLED


def test_a_cancelled_case_takes_no_lock_for_work_and_no_file(accessioner, supervisor, case):
    cancel(accessioner, case)
    with pytest.raises(ValidationError), transaction.atomic():
        lock_case_parts(actor=supervisor, case_id=case.pk)
    with pytest.raises(ValidationError) as caught:
        attach_files(actor=accessioner, case_id=case.pk, files=[object()])
    # The one refusal of a closed case (sign-out's fit with this item): code and stage, said
    # before any file is read.
    assert caught.value.code == "closed" and caught.value.params == {"stage": CANCELLED}


def test_a_cancelled_case_leaves_the_histology_queues(
    accessioner,
    supervisor,
    make_user,
    case,
    accession_args,
    punch,
    formalin,
):
    from catalog.models import Stain
    from catalog.services import create_stain
    from histology.microtomy import Cut, cut_slides
    from histology.selectors import grossing_queue, microtomy_queue, staining_queue
    from histology.services import gross_part

    assistant = make_user("assistant", "pathologists_assistant", grant=True)
    histo = make_user("histo", "histotechnologist")
    two = Case.objects.get(
        pk=accession_case(
            actor=accessioner,
            **accession_args(
                parts=[
                    {"site_text": "Skin, left", "procedure": punch, "fixative": formalin},
                    {"site_text": "Skin, right", "procedure": punch, "fixative": formalin},
                ]
            ),
        ).pk
    )
    first = list(two.parts.order_by("sequence"))[0]
    gross_part(
        actor=assistant,
        case_id=two.pk,
        part_id=first.pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=["Bisected", "Remaining tissue"],
    )
    create_stain(
        actor=supervisor, code="HE", name="Hematoxylin and eosin", kind="routine", is_default=True
    )
    blocks = list(first.blocks.order_by("number"))
    cut_slides(
        actor=histo,
        case_id=two.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=Stain.objects.get(code="HE").pk,
    )

    def listed():
        return (
            any(row["case_pk"] == two.pk for row in grossing_queue(histo)),
            any(row["case_pk"] == two.pk for row in microtomy_queue(histo)),
            any(row["case_pk"] == two.pk for row in staining_queue(histo)),
        )

    assert listed() == (True, True, True)
    cancel(accessioner, two)
    assert listed() == (False, False, False)
    assert any(row["case_pk"] == case.pk for row in grossing_queue(histo))


# --- move_case --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["supervisor", "admin"])
def test_move_case_is_open_to_the_supervisor_and_the_administrator(
    role,
    people,
    case,
    patient,
    other_patient,
):
    record = move(people[role], case, patient, other_patient)
    assert record.kind == CorrectionKind.MOVE


@pytest.mark.parametrize(
    "who",
    ["client_services", "pathologist", "billing", "histotechnologist", "portal", "inactive"],
)
def test_move_case_refuses_everyone_else(who, people, case, patient, other_patient):
    with pytest.raises(PermissionDenied):
        move(people[who], case, patient, other_patient)
    assert fresh(case).patient_id == patient.pk and not CaseCorrection.objects.exists()


def test_a_case_is_not_moved_to_its_own_patient(supervisor, case, patient):
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, patient)


def test_a_case_is_not_moved_to_an_inactive_patient(
    supervisor,
    case,
    patient,
    other_patient,
):
    set_patient_status(
        actor=supervisor,
        patient_id=other_patient.pk,
        expected_revision=other_patient.revision,
        is_active=False,
        reason=REASON,
    )
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient)
    assert fresh(case).patient_id == patient.pk


def test_demonstration_cases_and_laboratory_cases_stay_apart(
    supervisor,
    accessioner,
    case,
    patient,
    female,
    accession_args,
):
    demo = demonstration_patient(supervisor, female)
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, demo)
    demo_case = Case.objects.get(
        pk=accession_case(actor=accessioner, **accession_args(patient=demo, demonstration=True)).pk
    )
    assert demo_case.is_demonstration
    with pytest.raises(ValidationError):
        move(supervisor, demo_case, demo, patient)
    assert fresh(demo_case).patient_id == demo.pk and fresh(case).patient_id == patient.pk


def test_stale_revisions_are_refused(
    supervisor,
    accessioner,
    case,
    patient,
    other_patient,
):
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, expected_revision=5)
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, expected_revision=True)
    seen_from = patient.revision
    seen_to = other_patient.revision
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=seen_from,
        reason=REASON,
        other_names="Qqother",
    )
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, from_revision=seen_from)
    update_patient(
        actor=supervisor,
        patient_id=other_patient.pk,
        expected_revision=seen_to,
        reason=REASON,
        other_names="Qqother",
    )
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, to_revision=seen_to)
    correct(accessioner, case, details={"submitter_reference": "REQ-2"})
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, expected_revision=1)
    assert fresh(case).patient_id == patient.pk and CaseCorrection.objects.count() == 1


def test_the_patient_the_page_named_must_be_the_cases_patient(
    supervisor,
    case,
    patient,
    other_patient,
    female,
):
    third = Patient.objects.get(
        pk=create_patient(actor=supervisor, sex=female, family_name="Zzthird").pk
    )
    with pytest.raises(ValidationError):
        move(supervisor, case, other_patient, third)
    assert fresh(case).patient_id == patient.pk


@pytest.mark.parametrize(
    "service",
    [
        {"reason": ""},
        {"reason": "x" * 2001},
        {"from_patient": True},
        {"to_patient": "2"},
        {"from_revision": True},
        {"to_revision": None},
    ],
)
def test_move_case_refuses_typed_boundaries_as_validation_errors(
    service,
    supervisor,
    case,
    patient,
    other_patient,
):
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient, **service)


def test_a_move_names_the_new_patient_and_records_itself_in_three_histories(
    supervisor,
    case,
    patient,
    other_patient,
):
    before = fresh(case)
    record = move(supervisor, case, patient, other_patient)
    moved = fresh(case)
    assert moved.patient_id == other_patient.pk and moved.revision == before.revision + 1
    assert moved.sex_label == "Female" and moved.sex_at_collection_id == other_patient.sex_id
    expected_upper = moved.collected_on.year - 1990
    assert moved.age_range_upper_years == max(1, expected_upper)
    assert moved.age_range_upper_years != before.age_range_upper_years
    assert (record.kind, record.from_patient_id, record.to_patient_id) == (
        CorrectionKind.MOVE,
        patient.pk,
        other_patient.pk,
    )
    assert (record.previous_age_value, record.previous_age_unit) == (
        before.age_value,
        before.age_unit,
    )

    case_event = AuditEvent.objects.get(action="case.moved")
    away = AuditEvent.objects.get(
        action="patient.case_moved_away", object_type="patients.patient", object_id=str(patient.pk)
    )
    here = AuditEvent.objects.get(
        action="patient.case_moved_here",
        object_type="patients.patient",
        object_id=str(other_patient.pk),
    )
    for event in (case_event, away, here):
        text = whole_history(event)
        for kept in (patient.number, other_patient.number):
            assert kept in text
        if event is not case_event:  # the case's own event is about it (its object)
            assert case.number in text
        for never in ("Zzcasefamily", "Qqcasegiven", "Zzmoved", "Qqmoved", "1970", "1990", "1980"):
            assert never not in text

    expected = f"Case {case.number} moved from {patient.number} to {other_patient.number}."
    for who, title in (
        (patient, "Case moved to another patient"),
        (other_patient, "Case moved from another patient"),
    ):
        entries = patient_history(supervisor, who.pk)
        moves = [entry for entry in entries if entry["title"] == title]
        assert len(moves) == 1 and moves[0]["detail"] == expected
        assert moves[0]["reason"] == REASON


# --- after sign-out (a stage that closes) -----------------------------------------------------


def test_a_case_that_reached_a_closing_stage_is_not_corrected_moved_or_cancelled(
    monkeypatch,
    supervisor,
    accessioner,
    case,
    part,
    patient,
    other_patient,
    accession_args,
):
    second = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    monkeypatch.setattr(status, "STAGES", list(status.STAGES))
    status.register_stage("signed_test", "Signed (test)", Q(pk__in=[case.pk]), closed=True)
    assert Case.objects.filter(status.closed(), pk=case.pk).exists()
    with pytest.raises(ValidationError):
        correct(accessioner, case, details={"submitter_reference": "REQ-LATE"})
    with pytest.raises(ValidationError):
        correct_part(accessioner, case, part, site_text="Skin, late")
    with pytest.raises(ValidationError):
        cancel(accessioner, case)
    with pytest.raises(ValidationError):
        move(supervisor, case, patient, other_patient)
    assert fresh(case).cancelled_at is None and fresh(case).patient_id == patient.pk
    assert not CaseCorrection.objects.exists()
    # Another case is still corrected, moved and cancelled.
    record = correct(accessioner, second, details={"submitter_reference": "REQ-OPEN"})
    assert record.case_id == second.pk
    move(supervisor, second, patient, other_patient)
    cancel(accessioner, second)
    assert CaseCorrection.objects.filter(case=second).count() == 3
