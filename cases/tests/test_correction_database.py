"""The database's rules for corrections and cancellation (cases migration 0003), whatever path
makes the change: raw SQL against the tables, never the services. pytest-django keeps one
transaction for a test, so transaction_timestamp() is the same for all of it: each test that
expects a refusal has recorded no correction for the case it changes. Synthetic data only."""

# ruff: noqa: F811 - the `case` fixture is imported from test_corrections and used as a parameter

from datetime import date

import pytest
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder

from cases.models import Case, CaseCorrection, CorrectionKind, Part
from cases.tests import issued
from cases.tests.test_corrections import REASON, case, details_of  # noqa: F401
from patients.models import Patient
from patients.services import create_patient

pytestmark = pytest.mark.django_db


def run(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.rowcount


def refused(sql, params=(), *, error=IntegrityError, match=None):
    with pytest.raises(error, match=match), transaction.atomic():
        run(sql, params)


@pytest.fixture
def other(supervisor, female):
    facts = create_patient(
        actor=supervisor, sex=female, family_name="Zzother", birth_date=date(1990, 6, 1)
    )
    return Patient.objects.get(pk=facts.pk)


def record(case, **fields):
    """A correction row written directly (the database allows inserting one)."""
    from cases.corrections import _next_in_history

    recorded_at, sequence = _next_in_history(case.pk)
    values = {
        "case": case,
        "kind": CorrectionKind.DETAILS,
        "fields": ["collected_on"],
        "reason": REASON,
        "recorded_by": case.created_by,
        "recorded_at": recorded_at,
        "sequence": sequence,
    }
    values.update(fields)
    return CaseCorrection.objects.create(**values)


# --- A correction is history ------------------------------------------------------------------


def test_a_correction_is_never_updated_or_deleted(case):
    row = record(case)
    refused(
        "UPDATE cases_casecorrection SET reason = 'x' WHERE id = %s",
        [row.pk],
        error=DatabaseError,
    )
    refused("DELETE FROM cases_casecorrection WHERE id = %s", [row.pk], error=DatabaseError)
    refused("DELETE FROM cases_casecorrection", error=DatabaseError)
    assert CaseCorrection.objects.filter(pk=row.pk, reason=REASON).exists()


# --- What a case keeps unless a correction was recorded with the change -------------------------


def test_the_patient_does_not_change_without_a_move(case, other):
    refused(
        "UPDATE cases_case SET patient_id = %s WHERE id = %s",
        [other.pk, case.pk],
        match="only with the record of the move",
    )
    assert Case.objects.get(pk=case.pk).patient_id == case.patient_id


def test_a_correction_of_another_kind_or_other_patients_does_not_allow_a_move(
    case,
    other,
    supervisor,
    female,
):
    third = Patient.objects.get(
        pk=create_patient(actor=supervisor, sex=female, family_name="Zzthird").pk
    )
    record(case, kind=CorrectionKind.DETAILS, fields=["patient"])
    record(case, kind=CorrectionKind.MOVE, from_patient=case.patient, to_patient=third, fields=[])
    refused(
        "UPDATE cases_case SET patient_id = %s WHERE id = %s",
        [other.pk, case.pk],
        match="only with the record of the move",
    )


def test_the_collection_day_does_not_change_without_a_correction(case):
    refused(
        "UPDATE cases_case SET collected_on = %s WHERE id = %s",
        [date(2020, 1, 1), case.pk],
        match="collection day changes only",
    )
    record(case, kind=CorrectionKind.DETAILS, fields=["priority"])  # not naming the day
    refused(
        "UPDATE cases_case SET collected_on = %s WHERE id = %s",
        [date(2020, 1, 1), case.pk],
        match="collection day changes only",
    )


DAY_2019 = (
    "UPDATE cases_case SET collected_on = %s, age_range_upper_years = %s, age_value = NULL, "
    "age_unit = '' WHERE id = %s"
)


def test_the_collection_day_changes_with_its_correction_and_the_age_copied_again(case):
    before = Case.objects.get(pk=case.pk)
    record(case, kind=CorrectionKind.DETAILS, fields=["collected_on"])
    run(DAY_2019, [date(2019, 1, 1), 2019 - 1970, case.pk])
    after = Case.objects.get(pk=case.pk)
    assert after.collected_on == date(2019, 1, 1)
    assert after.age_range_upper_years == 49 != before.age_range_upper_years
    assert (after.age_value, after.age_unit) == (48, "years")


def test_a_new_collection_day_keeps_the_age_of_the_patient_on_that_day(case):
    record(case, kind=CorrectionKind.DETAILS, fields=["collected_on"])
    refused(DAY_2019, [date(2019, 1, 1), 12, case.pk], match="copies its patient")
    assert Case.objects.get(pk=case.pk).collected_on == case.collected_on


@pytest.mark.parametrize(
    "assignment",
    [
        "sex_label = 'Other'",
        "age_range_upper_years = age_range_upper_years + 1",
        "age_estimated = NOT age_estimated",
        "age_value = COALESCE(age_value, 0) + 1",
        "age_unit = 'days'",
        "sex_at_collection_id = NULL",
    ],
)
def test_the_copied_sex_and_age_do_not_change_alone(assignment, case):
    refused(
        f"UPDATE cases_case SET {assignment} WHERE id = %s",
        [case.pk],
        match="copied sex and age change only",
    )


def test_the_copied_sex_and_age_do_not_change_alone_even_with_a_correction_of_something_else(
    case,
):
    record(case, kind=CorrectionKind.DETAILS, fields=["priority"])
    refused(
        "UPDATE cases_case SET sex_label = 'Other' WHERE id = %s",
        [case.pk],
        match="copied sex and age change only",
    )


# --- Cancellation -----------------------------------------------------------------------------


def test_a_case_is_not_cancelled_without_its_cancellation_recorded(case):
    refused(
        "UPDATE cases_case SET cancelled_at = now() WHERE id = %s",
        [case.pk],
        match="only with the record of its cancellation",
    )
    record(case, kind=CorrectionKind.DETAILS, fields=["priority"])
    refused(
        "UPDATE cases_case SET cancelled_at = now() WHERE id = %s",
        [case.pk],
        match="only with the record of its cancellation",
    )
    assert Case.objects.get(pk=case.pk).cancelled_at is None


def test_a_cancelled_case_stays_cancelled(accessioner, case):
    issued.cancel_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=1,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
    )
    cancelled_at = Case.objects.get(pk=case.pk).cancelled_at
    assert cancelled_at is not None
    refused(
        "UPDATE cases_case SET cancelled_at = NULL WHERE id = %s",
        [case.pk],
        match="stays cancelled",
    )
    refused(
        "UPDATE cases_case SET cancelled_at = cancelled_at + interval '1 day' WHERE id = %s",
        [case.pk],
        match="stays cancelled",
    )
    assert Case.objects.get(pk=case.pk).cancelled_at == cancelled_at


def test_a_case_is_not_inserted_cancelled(case):
    """INSERT ... SELECT from an existing row, with a new number, sequence and submission. A
    born-open control insert is not tried: the number's own trigger refuses a sequence the
    counter has not issued, which setting up would need the counter for."""
    columns = [
        column.name
        for column in connection.introspection.get_table_description(
            connection.cursor(), "cases_case"
        )
    ]
    row = Case.objects.get(pk=case.pk)
    sequence = row.sequence + 500000
    number = f"{row.number.rsplit('-', 1)[0]}-{sequence:06d}"
    replaced = {
        "id": "(SELECT max(id) + 1000 FROM cases_case)",
        "number": "%s",
        "sequence": "%s",
        "submission_id": "gen_random_uuid()",
        "cancelled_at": "now()",
    }
    select = ", ".join(replaced.get(name, f'"{name}"') for name in columns)
    names = ", ".join(f'"{name}"' for name in columns)
    sql = f"INSERT INTO cases_case ({names}) SELECT {select} FROM cases_case WHERE id = %s"
    params = [number, sequence, case.pk]
    refused(sql, params, match="accessioned open")
    assert not Case.objects.filter(number=number).exists()


# --- The correction's own constraints ---------------------------------------------------------


def test_a_correction_row_keeps_to_its_constraints(case, other):
    part = Part.objects.get(case=case)
    bad = {
        "case_correction_kind": {"kind": "invented"},
        "case_correction_reason": {"reason": ""},
        "case_correction_part": {"kind": CorrectionKind.PART, "part": None},
        "case_correction_part_on_details": {"kind": CorrectionKind.DETAILS, "part": part},
        "case_correction_move_without_patients": {"kind": CorrectionKind.MOVE},
        "case_correction_move_without_target": {
            "kind": CorrectionKind.MOVE,
            "from_patient": case.patient,
        },
        "case_correction_move_same": {
            "kind": CorrectionKind.MOVE,
            "from_patient": other,
            "to_patient": other,
        },
        "case_correction_move_on_details": {
            "kind": CorrectionKind.DETAILS,
            "from_patient": case.patient,
            "to_patient": other,
        },
        "case_correction_age_whole": {"previous_age_value": 30, "previous_age_unit": ""},
        "case_correction_age_unit_alone": {
            "previous_age_value": None,
            "previous_age_unit": "years",
        },
        "case_correction_age_bad_unit": {"previous_age_value": 3, "previous_age_unit": "weeks"},
    }
    for name, fields in bad.items():
        with pytest.raises(IntegrityError), transaction.atomic():
            record(case, **fields)
        assert not CaseCorrection.objects.exists(), name
    good = [
        {"kind": CorrectionKind.PART, "part": part, "fields": ["site_text"]},
        {
            "kind": CorrectionKind.MOVE,
            "from_patient": case.patient,
            "to_patient": other,
            "fields": ["patient"],
        },
        {"kind": CorrectionKind.CANCEL, "fields": ["cancelled_at"]},
        {"previous_age_value": 30, "previous_age_unit": "years"},
    ]
    for fields in good:
        with transaction.atomic():
            record(case, **fields)
    assert CaseCorrection.objects.count() == len(good)


# --- Going back --------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_not_reversed_while_a_correction_exists(
    accessioner,
    case,
    stat,
):
    issued.correct_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=1,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
        **details_of(Case.objects.get(pk=case.pk), priority=stat.pk),
    )
    recorder = MigrationRecorder(connection)
    applied_before = set(recorder.applied_migrations())
    try:
        with pytest.raises(Exception, match=r"cases\.0003_corrections") as caught:
            call_command("migrate", "cases", "0002", verbosity=0, interactive=False)
        assert "stays applied" in str(caught.value)
    finally:
        # Dependent apps can be reversed before the cases migration refuses to reverse.
        call_command("migrate", verbosity=0, interactive=False)
    assert set(recorder.applied_migrations()) == applied_before
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM django_migrations "
            "WHERE app = 'cases' AND name = '0003_corrections'"
        )
        assert cursor.fetchone()[0] == 1
    assert CaseCorrection.objects.count() == 1
