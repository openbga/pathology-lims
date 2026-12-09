from dataclasses import replace
from datetime import date, time, timedelta
from importlib import import_module
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, CaseNumberCounter, Part
from cases.numbering import format_number
from cases.selectors import case_facts, part_rows
from cases.services import accession_case, lock_case_parts
from cases.status import status_of
from catalog.usage import prefix_in_use
from core.models import AuditEvent
from patients.models import Patient


def test_records_facts_parts_and_history(accessioner, accession_args, clinician, clinic_site):
    args = accession_args()
    row = {**args["parts"][0], "container_label": "Invented patient label"}
    case = accession_case(
        actor=accessioner,
        site=clinic_site,
        ordering_clinician=clinician,
        **{**args, "parts": [row] * 27},
    )
    assert case.number == format_number(args["case_type"].prefix, case.year, 1)
    assert prefix_in_use(case.case_type_id)
    assert case.age_unit == "years"
    assert case.sex_label == "Female"
    assert status_of(accessioner, case) == "accessioned"
    parts = part_rows(accessioner, case.pk)
    assert [p.designator for p in parts][-2:] == ["Z", "AA"]
    assert parts[0].label == f"{case.number}-A"
    assert parts[0].has_container_label
    events = AuditEvent.objects.filter(object_type__in=["cases.case", "cases.part"])
    assert events.count() == 28
    assert all(e.actor_id == accessioner.pk for e in events)
    assert "Invented patient label" not in str(list(events.values_list("after", flat=True)))
    assert "1970-03-15" not in str(list(events.values_list("after", flat=True)))
    type(args["patient"].sex).objects.filter(pk=case.sex_at_collection_id).update(
        name="Renamed sex"
    )
    assert case_facts(accessioner, case.pk).sex == "Female"


def test_existing_or_new_patient_atomic_and_retry(accessioner, accession_args, female):
    args = accession_args(
        patient=None,
        new_patient={
            "family_name": "Example-Synthetic",
            "sex": female.pk,
            "birth_date": date(1970, 1, 1),
        },
    )
    key = uuid4()
    before = Patient.objects.count()
    case = accession_case(actor=accessioner, submission_id=key, **args)
    repeated = accession_case(actor=accessioner, submission_id=key, **args)
    assert repeated.pk == case.pk
    assert Patient.objects.count() == before + 1
    assert CaseNumberCounter.objects.get().last == 1
    assert case.patient.family_name == "Example-Synthetic"


def test_refused_part_rolls_back_every_record(accessioner, accession_args, female):
    args = accession_args(
        patient=None, new_patient={"family_name": "Example-Atomic", "sex": female}
    )
    args["parts"].append({**args["parts"][0], "pieces": 0})
    before = Patient.objects.count()
    with pytest.raises(ValidationError):
        accession_case(actor=accessioner, **args)
    assert Patient.objects.count() == before
    assert not Case.objects.exists() and not CaseNumberCounter.objects.exists()


def test_wrong_site_clinician_and_stale_patient(
    accessioner, accession_args, other_clinic, clinic_site, clinician, stat
):
    for detail in ({"site": clinic_site}, {"ordering_clinician": clinician}):
        with pytest.raises(ValidationError):
            accession_case(actor=accessioner, **accession_args(client=other_clinic), **detail)
    with pytest.raises(ValidationError, match="patient changed"):
        accession_case(actor=accessioner, expected_patient_revision=0, **accession_args())
    for field in ("case_type", "priority", "procedure", "fixative"):
        args = accession_args(priority=stat)
        row = args.get(field) or args["parts"][0][field]
        type(row).objects.filter(pk=row.pk).update(is_active=False)
        with pytest.raises(ValidationError):
            accession_case(actor=accessioner, **args)
        type(row).objects.filter(pk=row.pk).update(is_active=True)


def test_roles_and_case_tree(accessioner, billing, make_user, clinic, accession_args):
    args = accession_args()
    for user in (billing, make_user("portal", client=clinic)):
        with pytest.raises(PermissionDenied):
            accession_case(actor=user, **args)
    first = accession_case(actor=accessioner, **args)
    second = accession_case(actor=accessioner, **args)
    part = first.parts.get()
    assert lock_case_parts(actor=billing, case_id=first.pk, part_ids=[part.pk])[1] == [part]
    with pytest.raises(ValidationError):
        lock_case_parts(actor=billing, case_id=second.pk, part_ids=[part])
    with pytest.raises(PermissionDenied):
        case_facts(make_user("unassigned"), first.pk)
    for change in (
        lambda: Case.objects.filter(pk=first.pk).update(number="S00-999999"),
        lambda: Part.objects.filter(pk=part.pk).update(case=second),
        lambda: CaseNumberCounter.objects.update(last=0),
        lambda: type(args["case_type"]).objects.filter(pk=first.case_type_id).update(prefix="NEW"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            change()


def test_invalid_collection_and_unknown_age(accessioner, accession_args, female):
    args = accession_args()
    with pytest.raises(ValidationError):
        accession_case(
            actor=accessioner, **{**args, "collected_on": args["collected_on"] + timedelta(days=1)}
        )
    case = accession_case(
        actor=accessioner,
        **{
            **args,
            "patient": None,
            "new_patient": {"family_name": "Example-Unknown", "sex": female},
        },
    )
    assert case.age_value is None and case.age_text == ""


def test_rechecks_identifier_and_rejects_a_late_file_failure(accessioner, accession_args, female):
    with pytest.raises(ValidationError, match="identifier changed"):
        accession_case(actor=accessioner, patient_lookup="NO-CURRENT-MATCH", **accession_args())
    args = accession_args(patient=None, new_patient={"family_name": "Example-File", "sex": female})
    before = (Patient.objects.count(), AuditEvent.objects.count())
    scan = inspect_bytes("original.txt", b"Synthetic requisition")
    with pytest.raises(ValidationError):
        accession_case(actor=accessioner, files=[scan, replace(scan, data=b"")], **args)
    assert (Patient.objects.count(), AuditEvent.objects.count()) == before
    assert not Case.objects.exists() and not Part.objects.exists()
    assert not CaseNumberCounter.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize("migration", ["0001_initial", "0002_case_database_rules"])
def test_migration_cannot_remove_case_records_or_their_history(
    migration, accessioner, accession_args
):
    guard = import_module(f"cases.migrations.{migration}").Migration.operations[-1].reverse_sql
    case = accession_case(actor=accessioner, **accession_args())
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
            cursor.execute(guard)
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("TRUNCATE cases_part, cases_case, cases_casenumbercounter")
        assert AuditEvent.objects.filter(object_type="cases.case", object_id=str(case.pk)).exists()
        with (
            pytest.raises(DatabaseError, match="audit events or access records"),
            transaction.atomic(),
        ):
            cursor.execute(guard)


def test_skipped_clock_hour_is_refused_even_when_received_another_day(
    accessioner, accession_args, settings
):
    settings.TIME_ZONE = "America/New_York"
    with pytest.raises(ValidationError, match="laboratory's time zone"):
        accession_case(
            actor=accessioner,
            **accession_args(collected_on=date(2025, 3, 9), collected_time=time(2, 30)),
        )
