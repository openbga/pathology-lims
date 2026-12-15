"""PostgreSQL protects choice snapshots and the personal authority chain."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.apps import apps
from django.contrib.auth.management import create_permissions
from django.contrib.auth.models import Permission
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from catalog import services
from catalog.models import (
    GynecologyAuthority,
    GynecologyChoice,
    GynecologyChoiceRevision,
    MarkerChoiceRevision,
)
from core.audit import record_event, snapshot
from core.models import AuditEvent

from .test_gynecology_settings import create, decide
from .test_gynecology_settings import subject as subject

pytestmark = pytest.mark.django_db
MIGRATION = "0007_gynecology_settings"


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_database_requires_fixed_identity_consistent_flags_and_each_revision(keeper):
    choice = create(keeper)
    rows = GynecologyChoice.objects.filter(pk=choice.pk)
    for values in (
        {"id": choice.pk + 1},
        {"code": "OTHER"},
        {"kind": "adequacy"},
        {"wording": "\u00a0"},
        {"position": 1000},
        {"allow_release": True},
        {"revision": 3, "wording": "Skipped"},
        {"revision": 2},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            rows.update(**{"revision": 2, **values})
    invalid = (
        {"kind": "adequacy", "is_negative": True},
        {"kind": "adequacy", "allow_release": True},
        {"kind": "unknown"},
        {"kind": "interpretation", "is_active": False},
        {"kind": "interpretation", "revision": 2},
    )
    for values in invalid:
        with pytest.raises(IntegrityError), transaction.atomic():
            GynecologyChoice.objects.create(code="TEST", wording="Example", **values)
    with pytest.raises(IntegrityError, match="with each change"), transaction.atomic():
        rows.update(position=1, revision=2)
        immediate()
    with pytest.raises(IntegrityError, match="with each change"), transaction.atomic():
        GynecologyChoice.objects.create(code="TEST", wording="Example", kind="adequacy")
        immediate()
    with (
        pytest.raises(IntegrityError, match="never deleted"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("DELETE FROM catalog_gynecologychoice WHERE id = %s", [choice.pk])
    assert rows.get().revision == 1


def test_personal_decisions_and_choice_revisions_cannot_be_edited_or_deleted(keeper, subject):
    for row in (create(keeper).revisions.get(), decide(keeper, subject)):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            type(row).objects.filter(pk=row.pk).update(reason="Changed")
        with (
            pytest.raises(DatabaseError, match="Historical records"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {row._meta.db_table} WHERE id = %s", [row.pk])


@pytest.mark.parametrize(
    "disagreement",
    ["keeper", "actor", "time", "wording", "flags", "reason", "blank", "prior", "decimal"],
)
def test_revision_must_match_choice_and_exact_audit(keeper, reader, disagreement):
    choice = create(keeper)
    before = snapshot(choice)
    with pytest.raises(IntegrityError, match="attributed history"), transaction.atomic():
        choice.position = 2
        choice.revision = 2
        choice.save()
        after = snapshot(choice)
        if disagreement == "decimal":
            after["revision"] = 2.0
        actor = reader if disagreement == "keeper" else keeper
        reason = " " if disagreement == "blank" else "New order"
        event = record_event(
            actor=actor,
            action="gynecologychoice.updated",
            obj=choice,
            before={} if disagreement == "prior" else before,
            after=after,
            reason=reason,
        )
        GynecologyChoiceRevision.objects.create(
            choice=choice,
            sequence=2,
            code=choice.code,
            kind=choice.kind,
            wording="Changed" if disagreement == "wording" else choice.wording,
            position=2,
            is_negative=disagreement == "flags",
            created_by=reader if disagreement == "actor" else actor,
            created_at=event.occurred_at + timedelta(seconds=int(disagreement == "time")),
            reason="Other" if disagreement == "reason" else reason,
            audit_event=event,
        )
        immediate()
    assert choice.revisions.count() == 1


def insert_decision(row, *, disagreement=None):
    """Supply a matching audit for a direct write unless testing disagreement with it."""
    after = {
        "user_id": row.user_id,
        "sequence": row.sequence,
        "previous_id": row.previous_id,
        "granted": row.granted,
    }
    if disagreement == "decimal":
        after["sequence"] = float(row.sequence)
    event = record_event(
        actor=row.created_by,
        action="gynecologyauthority.granted" if row.granted else "gynecologyauthority.withdrawn",
        obj=row,
        before=row.previous.audit_event.after if row.previous and disagreement != "prior" else {},
        after=after,
        reason="Other" if disagreement == "reason" else row.reason,
    )
    row.audit_event = event
    row.created_at = event.occurred_at + timedelta(seconds=int(disagreement == "time"))
    row.save(force_insert=True)
    immediate()


def test_database_checks_subject_and_keeper_for_first_decision(
    keeper, subject, make_user, portal_user
):
    admin = make_user("demo-admin", "admin")
    portal_user.groups.add(subject.groups.get())
    disabled = make_user("disabled", "cytotechnologist", is_active=False)
    for actor, user in (
        (keeper, admin),
        (keeper, portal_user),
        (keeper, disabled),
        (subject, subject),
    ):
        row = GynecologyAuthority(
            pk=10001, created_by=actor, user=user, granted=True, sequence=1, reason="New"
        )
        with pytest.raises(IntegrityError, match="catalog keeper"), transaction.atomic():
            insert_decision(row)
    row = GynecologyAuthority(
        pk=10001, created_by=keeper, user=subject, granted=False, sequence=1, reason="Withdraw"
    )
    with pytest.raises(IntegrityError, match="previous decision"), transaction.atomic():
        insert_decision(row)
    assert not GynecologyAuthority.objects.exists()


@pytest.mark.parametrize(
    "disagreement",
    ["subject", "sequence", "previous", "granted", "reason", "blank", "time", "prior", "decimal"],
)
def test_database_checks_previous_decision_reason_and_exact_audit(
    keeper, subject, make_user, disagreement
):
    previous = decide(keeper, subject)
    other = make_user("other", "cytotechnologist")
    row = GynecologyAuthority(
        pk=previous.pk + 1,
        created_by=keeper,
        user=other if disagreement == "subject" else subject,
        previous=None if disagreement == "previous" else previous,
        sequence=3 if disagreement == "sequence" else 2,
        granted=disagreement == "granted",
        reason="\u00a0" if disagreement == "blank" else "Withdraw",
    )
    with pytest.raises(IntegrityError, match="previous decision"), transaction.atomic():
        insert_decision(row, disagreement=disagreement)
    assert list(GynecologyAuthority.objects.all()) == [previous]
    assert AuditEvent.objects.filter(object_type=row._meta.label_lower).count() == 1


@pytest.mark.parametrize("model", [GynecologyChoice, GynecologyAuthority])
def test_even_detached_audit_history_blocks_reversal(keeper, model):
    guard = import_module(f"catalog.migrations.{MIGRATION}").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
    record_event(actor=keeper, action="example", obj=model(pk=10001))
    with (
        pytest.raises(DatabaseError, match="gynecologic settings history exists"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_populated_upgrade_keeps_existing_choices_and_assigns_no_authority(keeper, subject):
    old = [("catalog", "0006_marker_catalog"), ("accounts", "0006_review_access_records")]
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    grants = Permission.objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename=SUPERVISE_CYTOLOGY_CAPABILITY,
    )
    subject.user_permissions.add(grants.get())
    subject.groups.get().permissions.add(grants.get())
    try:
        executor.migrate(old)
        assert not grants.exists()
        marker = services.create_marker_choice(actor=keeper, code="LEGACY", name="Old marker")
        prior = marker.revisions.values().get()
        MigrationExecutor(connection).migrate(heads)
        create_permissions(apps.get_app_config("accounts"), verbosity=0)
        permission = grants.get()
        assert not permission.group_set.exists() and not permission.user_set.exists()
        assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
        assert MarkerChoiceRevision.objects.values().get(pk=prior["id"]) == prior
        decision = decide(keeper, subject)
        with pytest.raises(DatabaseError, match="gynecologic settings history exists"):
            MigrationExecutor(connection).migrate([old[0]])
        assert ("catalog", MIGRATION) in MigrationExecutor(connection).loader.applied_migrations
        assert GynecologyAuthority.objects.get() == decision
    finally:
        MigrationExecutor(connection).migrate(heads)
        create_permissions(apps.get_app_config("accounts"), verbosity=0)
