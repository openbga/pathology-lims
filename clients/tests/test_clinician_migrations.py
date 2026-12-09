"""Historical clinician migrations keep records and their history on reversal."""

from importlib import import_module
from inspect import getsource

import pytest
from django.db import DatabaseError, connection, transaction

from clients.models import IdentifierScheme
from core.audit import record_event

CLINICIAN_MIGRATIONS = (
    "clients.migrations.0003_clinicians_and_identifier_schemes",
    "clients.migrations.0004_clinician_database_rules",
)


@pytest.mark.parametrize("migration", CLINICIAN_MIGRATIONS)
def test_reverse_guard_sql_is_frozen_in_its_own_migration(migration):
    module = import_module(migration)
    guard = module.Migration.operations[-1].reverse_sql.strip()
    assert guard.startswith("DO $$")
    assert guard in getsource(module)


@pytest.mark.django_db
@pytest.mark.parametrize("migration", CLINICIAN_MIGRATIONS)
def test_reverse_guard_protects_rows_and_history_independently(migration, make_user):
    guard = import_module(migration).Migration.operations[-1].reverse_sql
    with connection.cursor() as cursor:
        cursor.execute(guard)  # empty tables
        scheme = IdentifierScheme.objects.create(code="TEST", name="Test scheme")
        with (
            pytest.raises(DatabaseError, match="1 clinicians.*0 audit events"),
            transaction.atomic(),
        ):
            cursor.execute(guard)
        record_event(
            actor=make_user("scheme-keeper", "supervisor"),
            action="identifier_scheme.created",
            obj=scheme,
        )
        # Patient identifiers name schemes too (patients.0001): CASCADE empties them with the
        # schemes on this disposable test database.
        cursor.execute("TRUNCATE clients_identifierscheme, clients_clinicianidentifier CASCADE")
        with (
            pytest.raises(DatabaseError, match="0 clinicians.*1 audit events"),
            transaction.atomic(),
        ):
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_reverse_guards_refuse_a_snapshot_older_than_the_table_locks(isolation):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        for name in CLINICIAN_MIGRATIONS:
            guard = import_module(name).Migration.operations[-1].reverse_sql
            with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
                cursor.execute(guard)
