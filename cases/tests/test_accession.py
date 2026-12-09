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
    case = Case.objects.get(pk=case.pk)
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
    assert Case.objects.get(pk=case.pk).patient.family_name == "Example-Synthetic"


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
    args = accession_args()
    # A different model can carry a valid patient id; only a Patient or its projection is accepted.
    with pytest.raises(ValidationError) as wrong_type:
        accession_case(
            actor=accessioner, **accession_args(patient=type(other_clinic)(pk=args["patient"].pk))
        )
    assert set(wrong_type.value.message_dict) == {"patient"}
    with pytest.raises(ValidationError) as malformed:
        accession_case(actor=accessioner, expected_patient_revision=0, **args)
    assert "expected_revision" in malformed.value.message_dict
    with pytest.raises(ValidationError, match="patient changed"):
        accession_case(
            actor=accessioner, expected_patient_revision=args["patient"].revision + 1, **args
        )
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
    part = Part.objects.get(case_id=first.pk)
    locked_case, locked_parts = lock_case_parts(actor=billing, case_id=first.pk, part_ids=[part.pk])
    assert locked_case.pk == first.pk
    assert [p.pk for p in locked_parts] == [part.pk]
    with pytest.raises(ValidationError):
        lock_case_parts(actor=billing, case_id=second.pk, part_ids=[part])
    with pytest.raises(PermissionDenied):
        case_facts(make_user("unassigned"), first.pk)
    for change in (
        lambda: Case.objects.filter(pk=first.pk).update(number="S00-999999"),
        lambda: Part.objects.filter(pk=part.pk).update(case_id=second.pk),
        lambda: CaseNumberCounter.objects.update(last=0),
        lambda: (
            type(args["case_type"]).objects.filter(pk=args["case_type"].pk).update(prefix="NEW")
        ),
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
    assert Case.objects.get(pk=case.pk).age_value is None
    assert case_facts(accessioner, case.pk).age == ""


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
        cursor.execute("CREATE TABLE cases_test_future_work (part_id bigint REFERENCES cases_part)")
        cursor.execute("CREATE TEMP TABLE unrelated_work (value integer)")
        cursor.execute(
            "INSERT INTO cases_test_future_work VALUES (%s)", [Part.objects.get(case_id=case.pk).pk]
        )
        cursor.execute("INSERT INTO unrelated_work VALUES (1)")
        cursor.execute("TRUNCATE cases_part, cases_case, cases_casenumbercounter CASCADE")
        cursor.execute(
            "SELECT (SELECT count(*) FROM cases_test_future_work), "
            "(SELECT count(*) FROM unrelated_work)"
        )
        assert cursor.fetchone() == (0, 1)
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


def test_receiver_requires_a_current_laboratory_role(
    accessioner, make_user, clinic, accession_args
):
    for receiver in (
        make_user("unrelated", "workshop"),
        make_user("norole"),
        make_user("inactive", "billing", is_active=False),
        make_user("external", "billing", client=clinic),
    ):
        with pytest.raises(ValidationError) as refused:
            accession_case(actor=accessioner, **accession_args(received_by=receiver))
        assert "received_by" in refused.value.message_dict
    mixed = make_user("mixed", "workshop", "billing")
    receipt = accession_case(actor=accessioner, **accession_args(received_by=mixed))
    assert Case.objects.get(pk=receipt.pk).received_by_id == mixed.pk


def test_missing_case_is_a_field_error(accessioner, billing, accession_args):
    case = accession_case(actor=accessioner, **accession_args())
    with pytest.raises(ValidationError) as refused:
        lock_case_parts(actor=billing, case_id=case.pk + 1000)
    assert set(refused.value.message_dict) == {"case"}
    locked, parts = lock_case_parts(actor=billing, case_id=case.pk, part_ids=[])
    assert locked.pk == case.pk and parts == []


def test_removal_is_bounded_by_the_local_collection_day_and_receipt(
    accessioner, accession_args, settings
):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    start = datetime(2025, 3, 9, tzinfo=zone)
    receipt = start.replace(hour=5)
    args = accession_args(collected_on=start.date(), received_at=receipt)
    for removed in (
        start - timedelta(seconds=1),
        start - timedelta(days=25000),
        receipt + timedelta(seconds=1),
    ):
        with pytest.raises(ValidationError, match="Removal|removed"):
            accession_case(
                actor=accessioner,
                **{**args, "parts": [{**args["parts"][0], "removed_at": removed}]},
            )
    for removed in (start, receipt):
        row = accession_case(
            actor=accessioner, **{**args, "parts": [{**args["parts"][0], "removed_at": removed}]}
        )
        assert Part.objects.get(case_id=row.pk).removed_at == removed
