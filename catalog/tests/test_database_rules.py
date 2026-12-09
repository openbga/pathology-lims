"""What the database itself refuses (migration 0003): a changed code or id, a deletion, and the
reverse of 0002 or 0003 while reference list records or their history exist."""

import importlib

import pytest
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder

from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue
from core.audit import record_event

pytestmark = pytest.mark.django_db

TABLES = {
    CaseType: "catalog_casetype",
    Procedure: "catalog_procedure",
    Fixative: "catalog_fixative",
    Priority: "catalog_priority",
    SexValue: "catalog_sexvalue",
}
every_model = pytest.mark.parametrize("model", list(TABLES), ids=[m.__name__ for m in TABLES])


@pytest.fixture
def record(existing):
    by_model = {obj.__class__: obj for obj in existing.values()}
    return lambda model: by_model[model]


@every_model
def test_a_code_change_is_refused_by_queryset_update(model, record):
    row = record(model)
    with pytest.raises(IntegrityError, match="code never changes"), transaction.atomic():
        model.objects.filter(pk=row.pk).update(code="OTHER")
    row.refresh_from_db()
    assert row.code != "OTHER"


@every_model
def test_a_code_change_is_refused_by_raw_sql_and_by_save(model, record):
    row = record(model)
    with pytest.raises(IntegrityError, match="code never changes"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {TABLES[model]} SET code = 'OTHER' WHERE id = %s", [row.pk])
    row.code = "SAVED"
    with pytest.raises(IntegrityError), transaction.atomic():
        row.save()


@every_model
def test_a_change_of_case_only_in_the_code_is_a_change_too(model, record):
    row = record(model)
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.filter(pk=row.pk).update(code=row.code.lower())


@every_model
def test_an_id_change_is_refused(model, record):
    row = record(model)
    with pytest.raises(IntegrityError, match="id of a"), transaction.atomic():
        model.objects.filter(pk=row.pk).update(id=row.pk + 1000)
    with pytest.raises(IntegrityError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {TABLES[model]} SET id = id + 1000 WHERE id = %s", [row.pk])
    assert model.objects.filter(pk=row.pk).exists()


@every_model
def test_a_deletion_is_refused_by_every_path(model, record):
    row = record(model)
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        model.objects.filter(pk=row.pk).delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.all().delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        row.delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {TABLES[model]}")
    assert model.objects.filter(pk=row.pk).exists()


@every_model
def test_other_columns_still_change_and_the_same_code_may_be_written_again(model, record):
    row = record(model)
    assert model.objects.filter(pk=row.pk).update(name="Renamed", revision=5) == 1
    assert model.objects.filter(pk=row.pk).update(code=row.code) == 1
    row.refresh_from_db()
    assert row.name == "Renamed" and row.revision == 5


@every_model
def test_a_code_in_lower_case_is_refused_by_the_database_format_check(model, record):
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.create(**{**_values(model), "code": "lower"})


def _values(model):
    values = {"code": "NEWCODE", "name": "Brand new"}
    if model is CaseType:
        values |= {"kind": "surgical", "prefix": "Q"}
    return values


# The reverse guards


def reverse_sql(module):
    path = importlib.import_module(f"catalog.migrations.{module}")
    return path.REFUSE_WHILE_KEPT


def run(sql):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql)


@pytest.mark.parametrize("module", ["0002_reference_lists", "0003_database_rules"])
def test_the_reverse_guards_pass_on_an_empty_database(module):
    run(reverse_sql(module))


@pytest.mark.parametrize("module", ["0002_reference_lists", "0003_database_rules"])
@every_model
def test_the_reverse_guards_refuse_while_a_record_exists(module, model, record):
    record(model)
    with pytest.raises(DatabaseError, match="stays applied"):
        run(reverse_sql(module))


@pytest.mark.parametrize("module", ["0002_reference_lists", "0003_database_rules"])
@every_model
def test_the_reverse_guards_refuse_while_only_the_history_of_a_record_exists(
    module, model, record, keeper
):
    row = record(model)
    record_event(actor=keeper, action="x.created", obj=row, after={}, reason="")
    with connection.cursor() as cursor:  # TRUNCATE fires no trigger: the rows go, the event stays
        # CASCADE: records of later apps that name the list's rows (patients name sex values) go
        # with them on this disposable test database.
        cursor.execute(f"TRUNCATE {TABLES[model]} CASCADE")
    assert not model.objects.exists()
    with pytest.raises(DatabaseError, match="stays applied"):
        run(reverse_sql(module))


@pytest.mark.django_db(transaction=True)
def test_unapplying_0002_is_refused_with_a_record_and_leaves_0003_applied(surgical):
    def applied():
        return set(
            MigrationRecorder(connection).applied_migrations().keys()  # (app, name)
        )

    assert ("catalog", "0003_database_rules") in applied()
    # One transaction: the later migrations that depend on catalog.0003 (the stain catalog's and
    # patients'), unapplied first, are put back with the refusal.
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            call_command("migrate", "catalog", "0002", verbosity=0)
    assert ("catalog", "0003_database_rules") in applied()
    assert ("catalog", "0002_reference_lists") in applied()
    assert CaseType.objects.filter(pk=surgical.pk).exists()
    # The database rules are still in force.
    with pytest.raises(IntegrityError), transaction.atomic():
        CaseType.objects.filter(pk=surgical.pk).update(code="OTHER")
