"""Timestamp each audit INSERT without changing history or requiring another read."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from core.audit import record_event
from core.models import AuditEvent, Lab


def statement_time():
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def current_writer(actor, lab, monkeypatch, django_assert_num_queries):
    start = statement_time()
    with transaction.atomic(), monkeypatch.context() as patch:
        patch.setattr(timezone, "now", lambda: start + timedelta(hours=2))
        with django_assert_num_queries(1) as queries:
            event = record_event(actor=actor, action="lab.profile_changed", obj=lab)
            assert isinstance(event.occurred_at, datetime) and timezone.is_aware(event.occurred_at)
    sql = queries[0]["sql"].upper()
    assert "STATEMENT_TIMESTAMP()" in sql and "RETURNING" in sql
    assert start <= event.occurred_at <= statement_time()
    assert AuditEvent.objects.get(pk=event.pk).occurred_at == event.occurred_at
    return event


@pytest.mark.django_db
def test_omitting_the_time_on_insert_uses_the_database_statement_clock(staff):
    actor = staff("clock-admin", "admin")
    lab = Lab.objects.create(name="Synthetic Laboratory")
    start = statement_time()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO core_auditevent (id, actor_id, action, object_type, object_id,
                                         before, after, reason, request_ref)
            VALUES (%s, %s, 'lab.profile_changed', 'core.lab', %s, '{}', '{}', '', '')
            RETURNING occurred_at, statement_timestamp()
            """,
            [uuid4(), actor.pk, str(lab.pk)],
        )
        at, statement = cursor.fetchone()
    assert start <= at == statement


@pytest.mark.django_db(transaction=True)
def test_audit_clock_upgrade_preserves_history_and_accepts_old_writers(
    staff, monkeypatch, django_assert_num_queries
):
    actor = staff("upgrade-admin", "admin")
    lab = Lab.objects.create(name="Synthetic Upgrade Laboratory")
    old = [("core", "0009_lab_case_delay")]
    new = [("core", "0010_audit_event_database_clock")]
    field = AuditEvent._meta.get_field("occurred_at")
    assert not field.editable and field.blank
    try:
        previous = MigrationExecutor(connection).migrate(old)
        OldEvent = previous.apps.get_model("core", "AuditEvent")

        def older_writer(at):
            with monkeypatch.context() as patch:
                patch.setattr(timezone, "now", lambda: at)
                event = OldEvent.objects.create(
                    actor_id=actor.pk,
                    action="lab.profile_changed",
                    object_type="core.lab",
                    object_id=str(lab.pk),
                    after={"city": "Exampleville"},
                )
            assert OldEvent.objects.get(pk=event.pk).occurred_at == at
            return event

        initial = older_writer(statement_time() - timedelta(days=1))
        original = OldEvent.objects.values().get(pk=initial.pk)
        current_writer(actor, lab, monkeypatch, django_assert_num_queries)
        upgraded = MigrationExecutor(connection).migrate(new)
        ClockEvent = upgraded.apps.get_model("core", "AuditEvent")
        assert AuditEvent.objects.values().get(pk=initial.pk) == original
        older_writer(statement_time() + timedelta(minutes=5))
        current = current_writer(actor, lab, monkeypatch, django_assert_num_queries)
        history = list(AuditEvent.objects.values())
        assert len(history) == 4
        for event in (initial, current):
            # Django checks related rows before DELETE. Only relations present at
            # core.0010 can be queried here, before the later revision tables exist.
            rows = ClockEvent.objects.filter(pk=event.pk)
            for attempt in (
                lambda rows=rows: rows.update(occurred_at=statement_time()),
                rows.delete,
            ):
                with pytest.raises(DatabaseError, match="cannot be updated or deleted"):
                    with transaction.atomic():
                        attempt()

        MigrationExecutor(connection).migrate(old)
        assert list(OldEvent.objects.values()) == history
        older_writer(statement_time())
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert AuditEvent.objects.count() == 5
    assert AuditEvent.objects.values().get(pk=initial.pk) == original
