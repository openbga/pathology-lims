"""The release checks are opt-in by real history. Reversal protects reads and changes too."""

from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from core.models import AuditEvent
from intraoperative.models import Entry

pytestmark = pytest.mark.django_db


def test_existing_case_unaffected_and_incomplete_entry_refused(drafted, signer):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT intraoperative_ready(%s, %s), intraoperative_recorded_at(%s)",
            [drafted.pk, signer.pk, drafted.pk],
        )
        assert cursor.fetchone() == (True, None)
        with pytest.raises(IntegrityError, match="first receipt"), transaction.atomic():
            Entry.objects.create(case=drafted, part=drafted.parts.first(), number=1)
            cursor.execute("SET CONSTRAINTS intraoperative_complete IMMEDIATE")
    assert not Entry.objects.exists()


def test_empty_guard_reversal_and_reinstall():
    rules = import_module("intraoperative.migrations.0002_guards")
    with connection.cursor() as cursor:
        cursor.execute(rules.DROP)
        cursor.execute(rules.Migration.operations[0].sql)
        cursor.execute("SELECT intraoperative_ready(1, 1)")
        assert cursor.fetchone() == (True,)


@pytest.mark.parametrize("migration", ["0001_initial", "0002_guards"])
def test_even_an_audit_without_its_receipt_protects_history(migration, accessioner):
    AuditEvent.objects.create(
        actor=accessioner,
        object_type="intraoperative.receipt",
        object_id="10",
        action="intraoperative.received",
    )
    reverse = import_module(f"intraoperative.migrations.{migration}").Migration.operations[-1]
    with pytest.raises(DatabaseError, match="Refusing to remove"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(reverse.reverse_sql)


def test_access_record_alone_protects_reversal(accessioner):
    from core.models import AccessRecord

    AccessRecord.objects.create(
        account=accessioner,
        object_type="intraoperative.result",
        object_id="11",
        kind=AccessRecord.Kind.HISTORY,
        capacity=AccessRecord.Capacity.LABORATORY,
    )
    with pytest.raises(DatabaseError, match="Refusing to remove"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(import_module("intraoperative.migrations.0002_guards").DROP)
