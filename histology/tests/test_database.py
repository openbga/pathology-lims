"""The database rules of grossing records and blocks (migration 0002), whatever changes them."""

from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction

from core.models import AuditEvent
from histology.models import Block, Grossing
from histology.services import withdraw_block

pytestmark = pytest.mark.django_db


def refused(sql, params=(), match=None):
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match=match), transaction.atomic():
            cursor.execute(sql, params)


def test_grossing_and_blocks_are_never_deleted(grossed):
    refused("DELETE FROM histology_grossing", match="never deleted")
    refused("DELETE FROM histology_block", match="never deleted")
    assert Grossing.objects.count() == 1 and Block.objects.count() == 2


@pytest.mark.parametrize("column", ["number", "part_id", "created_by_id", "created_at"])
def test_block_identity_is_fixed(grossed, parts, supervisor, column):
    block = Block.objects.get(number=1)
    value = {
        "number": 9,
        "part_id": parts[1].pk,
        "created_by_id": supervisor.pk,
        "created_at": "2001-01-01T00:00:00Z",
    }[column]
    refused(
        f"UPDATE histology_block SET {column} = %s WHERE id = %s",
        [value, block.pk],
        match="keeps its id",
    )
    refused(
        "UPDATE histology_block SET number = number + 10",  # a queryset-style bulk update
        match="keeps its id",
    )


@pytest.mark.parametrize("column", ["part_id", "grossed_by_id", "grossed_at"])
def test_grossing_identity_is_fixed(grossed, parts, supervisor, column):
    value = {
        "part_id": parts[1].pk,
        "grossed_by_id": supervisor.pk,
        "grossed_at": "2001-01-01T00:00:00Z",
    }[column]
    refused(
        f"UPDATE histology_grossing SET {column} = %s WHERE id = %s",
        [value, grossed.pk],
        match="keeps its id",
    )


def test_grossing_text_may_still_change(grossed):
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE histology_grossing SET description = 'Changed', revision = 2 WHERE id = %s",
            [grossed.pk],
        )
    grossed.refresh_from_db()
    assert grossed.description == "Changed"


INSERT = (
    "INSERT INTO histology_block (part_id, number, content_note, created_at, created_by_id, "
    "withdrawn_reason, revision) VALUES (%s, %s, 'Raw', now(), %s, '', 1)"
)


@pytest.mark.parametrize("number", [5, 2, 1, 4])
def test_block_number_must_be_the_next_of_its_part(grossed, parts, assistant, number):
    refused(INSERT, [parts[0].pk, number, assistant.pk], match="next of its part")
    assert Block.objects.count() == 2


def test_block_number_next_is_accepted_and_numbers_are_per_part(grossed, parts, assistant):
    with connection.cursor() as cursor:
        cursor.execute(INSERT, [parts[0].pk, 3, assistant.pk])
        cursor.execute(INSERT, [parts[1].pk, 1, assistant.pk])
    assert Block.objects.count() == 4


def test_withdrawn_block_stays_withdrawn(grossed, assistant, case):
    block = Block.objects.get(number=1)
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=block.pk, expected_revision=1, reason="Why"
    )
    refused(
        "UPDATE histology_block SET withdrawn_at = NULL, withdrawn_by_id = NULL, "
        "withdrawn_reason = '' WHERE id = %s",
        [block.pk],
        match="stays withdrawn",
    )
    refused(
        "UPDATE histology_block SET withdrawn_reason = 'Other' WHERE id = %s",
        [block.pk],
        match="stays withdrawn",
    )
    refused("UPDATE histology_block SET withdrawn_at = NULL WHERE id = %s", [block.pk], match=None)


def test_withdrawn_is_whole(grossed, assistant):
    block = Block.objects.get(number=2)
    refused(
        "UPDATE histology_block SET withdrawn_at = now(), withdrawn_by_id = %s WHERE id = %s",
        [assistant.pk, block.pk],
        match="block_withdrawn_whole",
    )
    refused(
        "UPDATE histology_block SET withdrawn_reason = 'Reason only' WHERE id = %s",
        [block.pk],
        match="block_withdrawn_whole",
    )
    block.refresh_from_db()
    assert block.withdrawn_at is None


MIGRATIONS = ("0001_initial", "0002_histology_database_rules")


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_reverse_guard_refuses_while_grossing_exists(migration, grossed):
    guard = import_module(f"histology.migrations.{migration}")
    sql = guard.Migration.operations[-1].reverse_sql
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match=f"Refusing to unapply histology.{migration[:4]}"):
            with transaction.atomic():
                cursor.execute(sql)
    # The records and their history stay.
    assert (
        Grossing.objects.exists()
        and AuditEvent.objects.filter(object_type="histology.grossing").exists()
    )
    # Triggers are still in place: the guard ran before any rule was dropped.
    refused("DELETE FROM histology_block", match="never deleted")


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_reverse_guard_passes_when_nothing_is_recorded(migration, db):
    guard = import_module(f"histology.migrations.{migration}")
    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute(guard.Migration.operations[-1].reverse_sql)
