"""The database keeps the correction rules for every writer (review CC-11, CC-12, CC-13): a
correctable detail of a case or a part changes only with the correction that names it, recorded in
the same transaction; a part's correction names a part of its own case; the reverse guard refuses
an older snapshot, as its neighbours do. The independent review's checks are adopted, with each
rule exercised. Synthetic data only."""

# The page tests' fixture `case` is imported by name.
# ruff: noqa: F811

from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction

from cases.models import Case, CaseCorrection, CorrectionKind
from cases.services import accession_case
from cases.tests.test_correction_services import correct, correct_part

from .test_correction_pages import case  # noqa: F401

pytestmark = pytest.mark.django_db


def refused(sql, params=()):
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


@pytest.mark.parametrize(
    ("table", "column"),
    [("cases_case", "submitter_reference"), ("cases_part", "site_text")],
)
def test_db_correction_history_covers_normal_detail_columns(table, column):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pg_get_functiondef(t.tgfoid)
              FROM pg_trigger t
              JOIN pg_attribute a ON a.attrelid=t.tgrelid AND a.attname=%s
             WHERE t.tgrelid=%s::regclass AND NOT t.tgisinternal
               AND (t.tgtype::int & 16) <> 0
               AND (cardinality(t.tgattr::smallint[]) = 0 OR a.attnum=ANY(t.tgattr))
            """,
            [column, table],
        )
        functions = [row[0].lower() for row in cursor.fetchall()]
    assert any("casecorrection" in f for f in functions)


@pytest.mark.parametrize(
    "assignment",
    [
        "submitter_reference = 'WRITTEN-ROUND-THE-SERVICE'",
        "clinical_history = 'x'",
        "received_via = 'post'",
        "requisition_codes = 'Z00'",
        "collected_time = '09:00'",
        "received_at = received_at - interval '1 hour'",
    ],
)
def test_a_case_detail_does_not_change_without_its_correction(case, assignment):
    refused(f"UPDATE cases_case SET {assignment} WHERE id = %s", [case.pk])


@pytest.mark.parametrize(
    "assignment",
    [
        "site_text = 'Written round the service'",
        "containers = containers + 1",
        "container_label = 'Written round the service'",
        "pieces = 3",
    ],
)
def test_a_part_detail_does_not_change_without_its_correction(case, assignment):
    refused(f"UPDATE cases_part SET {assignment} WHERE case_id = %s", [case.pk])


def test_a_correction_of_one_detail_does_not_allow_another(case, accessioner, stat):
    """The correction must name the field: a correction of the priority in the same transaction
    does not let the submitter's reference change."""
    with pytest.raises(DatabaseError), transaction.atomic():
        correct(accessioner, case, details={"priority": stat.pk})
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE cases_case SET submitter_reference = 'SMUGGLED' WHERE id = %s", [case.pk]
            )


def test_the_services_still_correct_every_detail(case, accessioner, viewer_accessioner, stat):
    correct(accessioner, case, details={"submitter_reference": "REQ-SERVICE", "priority": stat.pk})
    correct_part(viewer_accessioner, case, case.parts.get(), site_text="Skin, C", containers=2)
    correct_part(viewer_accessioner, case, case.parts.get(), container_label="Invented label 5")
    case.refresh_from_db()
    assert case.submitter_reference == "REQ-SERVICE"
    assert CaseCorrection.objects.filter(case=case).count() == 3


def test_correction_schema_enforces_same_case_for_specimen_part():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT pg_get_functiondef(tgfoid) FROM pg_trigger
            WHERE tgrelid = 'cases_casecorrection'::regclass AND NOT tgisinternal
              AND (tgtype::int & 4) <> 0
        """)
        insert_functions = [row[0].lower() for row in cursor.fetchall()]
    assert any("case_id" in f and "part_id" in f for f in insert_functions)


def test_a_part_correction_names_a_part_of_its_own_case(case, accessioner, accession_args):
    other = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    foreign = other.parts.get()
    from cases.corrections import _next_in_history

    recorded_at, sequence = _next_in_history(case.pk)
    with pytest.raises(DatabaseError), transaction.atomic():
        CaseCorrection.objects.create(
            case=case,
            part=foreign,
            kind=CorrectionKind.PART,
            fields=["site_text"],
            reason="A part of another case.",
            recorded_by=accessioner,
            recorded_at=recorded_at,
            sequence=sequence,
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_case_reverse_guard_requires_read_committed(level):
    guard = import_module("cases.migrations.0003_corrections").GUARD
    assert not CaseCorrection.objects.exists()
    with pytest.raises(DatabaseError, match="(?i)read committed"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_case_reverse_guard_passes_an_empty_database_at_read_committed():
    guard = import_module("cases.migrations.0003_corrections").GUARD
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(guard)
