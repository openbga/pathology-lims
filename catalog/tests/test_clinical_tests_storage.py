"""What PostgreSQL itself keeps true of the clinical test catalog (migration 0012)."""

import importlib
import threading

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from catalog import clinical_tests, services
from catalog.models import (
    ClinicalSection,
    ClinicalTest,
    ClinicalTestVersion,
    ResultField,
    SpecimenType,
    Unit,
)
from catalog.revisions import checksum

migration = importlib.import_module("catalog.migrations.0012_clinical_tests")


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def set_up(keeper):
    section = services.create_clinical_section(actor=keeper, code="CHEM", name="Chemistry")
    kind = services.create_specimen_type(actor=keeper, code="SERUM", name="Serum")
    unit = services.create_unit(actor=keeper, code="MMOL-L", name="Millimoles", symbol="mmol/L")
    test = clinical_tests.create_test(
        actor=keeper, code="GLU", name="Glucose", section=section, specimen_types=[kind]
    )
    clinical_tests.add_field(
        actor=keeper,
        test_id=test.pk,
        code="GLU",
        name="Glucose",
        kind="numeric",
        unit=unit,
        decimals=1,
    )
    return test


@pytest.fixture
def glucose(keeper):
    test = set_up(keeper)
    immediate()  # what the services wrote passes the checks made at commit
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    return test


MODELS = (ClinicalSection, SpecimenType, Unit, ClinicalTest, ResultField)


@pytest.mark.django_db
@pytest.mark.parametrize("model", MODELS)
def test_codes_ids_and_rows_are_kept(model, glucose):
    rows = model.objects.all()
    pk = rows.get().pk
    for attempt in (
        lambda: rows.update(code="OTHER"),
        lambda: rows.update(id=pk + 1000),
        lambda: rows._raw_delete(rows.db),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            attempt()
    assert rows.get().pk == pk


@pytest.mark.django_db
def test_meaning_is_fixed(keeper, glucose):
    other = clinical_tests.create_test(
        actor=keeper,
        code="OTHER",
        name="Other",
        section=glucose.section,
        specimen_types=glucose.specimen_types.all(),
    )
    for rows, values in (
        (Unit.objects.all(), {"symbol": "g/L"}),
        (ResultField.objects.all(), {"kind": "text", "unit": None, "decimals": None}),
        (ResultField.objects.all(), {"test": other}),
        (ClinicalTestVersion.objects.all(), {"reason": "Rewritten"}),
    ):
        with pytest.raises(DatabaseError, match="never change|keeps its"), transaction.atomic():
            rows.update(**values)
    versions = ClinicalTestVersion.objects.all()
    with pytest.raises(DatabaseError, match="never"), transaction.atomic():
        versions._raw_delete(versions.db)


@pytest.mark.django_db
def test_a_change_without_its_version_does_not_commit(glucose):
    link = ClinicalTest.specimen_types.through.objects
    urine = SpecimenType.objects.create(code="URINE", name="Urine")
    for attempt in (
        lambda: ClinicalTest.objects.update(name="Renamed"),
        lambda: ResultField.objects.update(decimals=3),
        lambda: ResultField.objects.update(is_active=False),
        lambda: link.create(clinicaltest=glucose, specimentype=urine),
        lambda: link.all().delete(),
        lambda: ClinicalTest.objects.create(code="NEW", name="New", section=glucose.section),
    ):
        with pytest.raises(IntegrityError, match="next version"), transaction.atomic():
            attempt()
            immediate()
    # A test's status and a section's name are not what a version holds back.
    with transaction.atomic():
        ClinicalTest.objects.update(is_active=False)
        ClinicalSection.objects.update(name="Core laboratory")
        immediate()


@pytest.mark.django_db
def test_a_specimen_type_moved_to_another_test_needs_both_versions(keeper, glucose):
    urine = services.create_specimen_type(actor=keeper, code="URINE", name="Urine")
    other = clinical_tests.create_test(
        actor=keeper, code="OTHER", name="Other", section=glucose.section, specimen_types=[urine]
    )
    with pytest.raises(IntegrityError, match="next version"), transaction.atomic():
        glucose.specimen_types.through.objects.filter(clinicaltest=glucose).update(
            clinicaltest=other
        )
        clinical_tests._freeze(other, keeper, "Moved")
        immediate()


@pytest.mark.django_db
def test_a_version_holds_the_test_as_it_is_with_its_number_and_checksum(keeper, glucose):
    data = clinical_tests.content(glucose)
    forged = {**data, "test": {**data["test"], "name": "Forged"}}
    for values, message in (
        ({"sequence": 5, "data": data, "data_sha256": checksum(data)}, "next number"),
        ({"sequence": 3, "data": forged, "data_sha256": checksum(forged)}, "holds what its test"),
        ({"sequence": 3, "data": data, "data_sha256": "0" * 64}, "checksum"),
    ):
        with pytest.raises(IntegrityError, match=message), transaction.atomic():
            ClinicalTestVersion.objects.create(test=glucose, created_by=keeper, **values)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "values",
    [
        {"kind": "numeric", "decimals": None},
        {"kind": "numeric", "decimals": 7},
        {"kind": "choice", "choices": []},
        {"kind": "text", "choices": ["A"]},
        {"kind": "text", "decimals": 1},
        {"kind": "date"},
    ],
)
def test_each_result_type_takes_its_own_details_only(glucose, values):
    with pytest.raises(IntegrityError, match="resultfield_kind_details"), transaction.atomic():
        ResultField.objects.create(test=glucose, code="NEW", name="New", **values)


@pytest.mark.django_db
def test_unapplying_is_refused_while_records_exist(keeper):
    with connection.cursor() as cursor:
        cursor.execute(migration.REVERSE_GUARD)
    services.create_unit(actor=keeper, code="G-L", name="Grams per liter", symbol="g/L")
    with (
        pytest.raises(DatabaseError, match="stays applied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.REVERSE_GUARD)


@pytest.mark.django_db(transaction=True)
def test_two_changes_at_once_take_the_versions_in_turn(keeper):
    test = set_up(keeper)
    start, results = threading.Barrier(2, timeout=20), []

    def add(code):
        try:
            start.wait()
            clinical_tests.add_field(
                actor=keeper, test_id=test.pk, code=code, name=code, kind="text"
            )
            results.append("saved")
        except Exception as error:
            results.append(repr(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=add, args=(code,)) for code in ("ONE", "TWO")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert results == ["saved", "saved"]
    versions = list(test.versions.order_by("sequence"))
    assert [v.sequence for v in versions] == [1, 2, 3, 4]
    assert {f["code"] for f in versions[-1].data["test"]["fields"]} == {"GLU", "ONE", "TWO"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("model", [ClinicalSection, SpecimenType, Unit])
def test_an_entry_retired_meanwhile_is_not_taken(keeper, model):
    test = set_up(keeper)
    if model is Unit:  # one the test's first field uses, which does not offer it to another
        entry = Unit.objects.get()
        values = {"kind": "numeric", "unit": entry.pk, "decimals": 0}
    elif model is SpecimenType:
        entry = services.create_specimen_type(actor=keeper, code="URINE", name="Urine")
        values = {"specimen_types": [entry.pk]}
    else:
        entry = services.create_clinical_section(actor=keeper, code="HEME", name="Hematology")
        values = {"section": entry.pk}
    before = clinical_tests.latest_version(test).sequence
    results = []

    def save():
        try:
            if model is Unit:
                clinical_tests.add_field(
                    actor=keeper, test_id=test.pk, code="NEW", name="New", **values
                )
            else:
                clinical_tests.update_test(
                    actor=keeper, test_id=test.pk, expected_revision=1, reason="Moved", **values
                )
            results.append("saved")
        except Exception as error:
            results.append(str(error))
        finally:
            connection.close()

    thread = threading.Thread(target=save)
    with transaction.atomic():
        # Holds the entry's row as the service does; the other change waits for the commit.
        model.objects.select_for_update().get(pk=entry.pk)
        thread.start()
        thread.join(1)
        assert thread.is_alive()
        model.objects.filter(pk=entry.pk).update(is_active=False, revision=2)
    thread.join(30)
    assert "is retired" in results[0]
    assert clinical_tests.latest_version(test).sequence == before
