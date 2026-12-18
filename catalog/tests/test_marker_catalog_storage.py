"""PostgreSQL independently verifies marker history and protects earlier installations."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from catalog import revisions, services
from catalog.models import (
    MARKER_FIELDS,
    MarkerChoice,
    MarkerChoiceRevision,
    MarkerPanel,
    MarkerPanelMember,
    MarkerPanelRevision,
    Stain,
    StainRevision,
)
from core.audit import record_event, snapshot
from core.models import AuditEvent

pytestmark = pytest.mark.django_db
MIGRATION = "0006_marker_catalog"
PREVIOUS = ("catalog", "0005_stain_catalog_rules")


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


@pytest.fixture
def stain(keeper):
    return services.create_stain(
        actor=keeper, code="DEMO-A", name="Example A", kind="ihc", clone="Invented"
    )


@pytest.fixture
def choice(keeper):
    return services.create_marker_choice(actor=keeper, code="DEMO-C", name="Sample choice")


@pytest.fixture
def panel(keeper, stain):
    return services.create_marker_panel(
        actor=keeper,
        code="DEMO-P",
        name="Sample panel",
        member_revision_ids=[stain.revisions.get().pk],
    )


@pytest.mark.parametrize("field", MARKER_FIELDS)
def test_database_checks_each_marker_detail_on_insert_and_at_commit(field, keeper, stain):
    forged = revisions.content(stain)
    forged["stain"][field] = "Changed"
    with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
        StainRevision.objects.create(
            stain=stain,
            sequence=2,
            data=forged,
            data_sha256=revisions.checksum(forged),
            created_by=keeper,
        )
    with pytest.raises(IntegrityError, match="saved with its next revision"), transaction.atomic():
        Stain.objects.filter(pk=stain.pk).update(**{field: "Changed"})
        immediate()
    with pytest.raises(IntegrityError, match="saved with its next revision"), transaction.atomic():
        Stain.objects.create(code="BARE", name="Bare", kind="ish", **{field: "New"})
        immediate()
    with pytest.raises(IntegrityError, match="stain_marker_details"), transaction.atomic():
        Stain.objects.create(code="OTHER", name="Other", kind="other", **{field: "New"})
    assert stain.revisions.count() == 1


def test_version_shape_checksum_and_retirement_counter_are_protected(stain, keeper):
    row = Stain.objects.filter(pk=stain.pk)
    data = revisions.content(stain)
    legacy = {"stain": data["stain"].copy(), "format": revisions.FORMAT}
    for field in MARKER_FIELDS:
        del legacy["stain"][field]
    for forged in (
        legacy,
        {**data, "format": revisions.FORMAT},
        {**data, "stain": {**data["stain"], "extra": "Demo"}},
        {**data, "stain": {**data["stain"], "id": stain.pk + 0.0}},
    ):
        with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
            StainRevision.objects.create(
                stain=stain,
                sequence=2,
                data=forged,
                data_sha256=stain.revisions.get().data_sha256,
                created_by=keeper,
            )
    with pytest.raises(IntegrityError, match="checksum"), transaction.atomic():
        StainRevision.objects.create(
            stain=stain,
            sequence=2,
            data=data,
            data_sha256=revisions.checksum(legacy),
            created_by=keeper,
        )
    with pytest.raises(IntegrityError, match="retirement count"), transaction.atomic():
        row.update(retirements=1)
    row.update(is_active=False)
    row.update(is_active=True)
    with pytest.raises(IntegrityError, match="retirement count"), transaction.atomic():
        row.update(retirements=0)
    assert row.get().retirements == 1 and stain.revisions.count() == 1


@pytest.mark.parametrize("fixture", ["choice", "panel"])
def test_codes_names_and_complete_sequential_history_are_database_rules(fixture, request):
    record = request.getfixturevalue(fixture)
    model = type(record)
    rows = model.objects.filter(pk=record.pk)
    for values in (
        {"id": record.pk + 1, "revision": 2},
        {"code": "NEW", "revision": 2},
        {"name": "Another", "revision": 3},
        {"name": "Changed"},
        {"name": "\u00a0", "revision": 2},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            rows.update(**values)
    with pytest.raises(IntegrityError, match="attributed marker revision"), transaction.atomic():
        rows.update(name="No history", revision=2)
        immediate()
    with pytest.raises(IntegrityError, match="attributed marker revision"), transaction.atomic():
        model.objects.create(code="NEW", name="No history")
        immediate()
    for values in (
        {"code": "OTHER", "name": record.name.upper()},
        {"code": record.code, "name": "Other"},
    ):
        with pytest.raises(IntegrityError, match="duplicate key"), transaction.atomic():
            model.objects.create(**values)
    with (
        pytest.raises(IntegrityError, match="never deleted"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(f"DELETE FROM {model._meta.db_table} WHERE id = %s", [record.pk])
    assert rows.get().revision == 1 and record.revisions.count() == 1


def test_no_revision_or_position_can_be_rewritten_deleted_or_extended(choice, panel, stain):
    revision = panel.revisions.get()
    for rows, field in (
        (choice.revisions.all(), "reason"),
        (panel.revisions.all(), "reason"),
        (revision.members.all(), "position"),
    ):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            rows.update(**{field: 2 if field == "position" else "Other"})
        with (
            pytest.raises(DatabaseError, match="Historical records"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {rows.model._meta.db_table}")
    with pytest.raises(IntegrityError, match="recorded position"), transaction.atomic():
        MarkerPanelMember.objects.create(
            panel_revision=revision, position=2, stain_revision=stain.revisions.get(), retirements=0
        )


@pytest.mark.parametrize(
    "changed",
    [
        "actor",
        "missing_actor",
        "time",
        "position",
        "name",
        "reason",
        "no_reason",
        "no_change",
        "before",
    ],
)
def test_a_revision_must_match_both_the_change_and_its_event(choice, keeper, reader, changed):
    message = "created_by_id" if changed == "missing_actor" else "attributed history"
    with pytest.raises(IntegrityError, match=message), transaction.atomic():
        before = snapshot(choice)
        if changed != "no_change":
            choice.name = "Test wording"
        choice.revision += 1
        choice.save()
        reason = " " if changed == "no_reason" else "Test change"
        event = record_event(
            actor=keeper,
            action="markerchoice.updated",
            obj=choice,
            before={} if changed == "before" else before,
            after=snapshot(choice),
            reason=reason,
        )
        MarkerChoiceRevision.objects.create(
            choice=choice,
            sequence=2,
            code=choice.code,
            name=choice.name if changed != "name" else "Different",
            is_active=True,
            position=choice.position if changed != "position" else 3,
            created_by={"actor": reader, "missing_actor": None}.get(changed, keeper),
            created_at=event.occurred_at + timedelta(seconds=int(changed == "time")),
            audit_event=event,
            reason=reason if changed != "reason" else "Other",
        )
        immediate()
    assert choice.revisions.count() == 1


def test_audit_event_requires_an_actor(choice):
    with pytest.raises(IntegrityError, match="actor_id"), transaction.atomic():
        record_event(actor=None, action="markerchoice.updated", obj=choice)
    assert AuditEvent.objects.filter(object_type="catalog.markerchoice").count() == 1


def raw_panel(keeper, revisions, *, omit_last=False, reverse=False, retirements=0):
    """Bypass service validation, including its locks, while supplying matching attribution."""
    panel = MarkerPanel.objects.create(code="RAW", name="Direct example")
    members = [{"stain_revision_id": rev.pk, "retirements": retirements} for rev in revisions]
    event = record_event(
        actor=keeper,
        action="markerpanel.created",
        obj=panel,
        after={**snapshot(panel), "members": members},
    )
    revision = MarkerPanelRevision.objects.create(
        panel=panel,
        sequence=1,
        code=panel.code,
        name=panel.name,
        is_active=True,
        member_count=len(members),
        created_by=keeper,
        created_at=event.occurred_at,
        audit_event=event,
    )
    if omit_last:
        members.pop()
    if reverse:
        members.reverse()
    for position, member in enumerate(members, 1):
        MarkerPanelMember.objects.create(panel_revision=revision, position=position, **member)
    immediate()


def test_database_requires_complete_ordered_distinct_active_members(keeper, stain):
    a = stain.revisions.get()
    b = services.create_stain(
        actor=keeper, code="DEMO-B", name="Example B", kind="ish"
    ).revisions.get()
    other = services.create_stain(
        actor=keeper, code="DEMO-C", name="Example C", kind="other"
    ).revisions.get()
    for roster, changes, message in (
        ([], {}, "markerpanel_not_empty"),
        ([a, b], {"omit_last": True}, "exactly once"),
        ([a, b], {"reverse": True}, "recorded position"),
        ([a, a], {}, "markerpanel_member_once"),
        ([a, other], {}, "active marker"),
        ([a], {"retirements": 1}, "active marker"),
    ):
        with pytest.raises(IntegrityError, match=message), transaction.atomic():
            raw_panel(keeper, roster, **changes)
    # A transient kind change cannot admit an earlier non-marker revision before
    # the stain's own deferred check fires at commit.
    with pytest.raises(IntegrityError, match="active marker"), transaction.atomic():
        Stain.objects.filter(pk=other.stain_id).update(kind="ish")
        raw_panel(keeper, [other])
    Stain.objects.filter(pk=stain.pk).update(is_active=False)
    with pytest.raises(IntegrityError, match="active marker"), transaction.atomic():
        raw_panel(keeper, [a, b])
    Stain.objects.filter(pk=stain.pk).update(is_active=True)
    with pytest.raises(IntegrityError, match="active marker"), transaction.atomic():
        raw_panel(keeper, [a, b])
    services.update_stain(
        actor=keeper, stain_id=b.stain_id, expected_revision=1, reason="Changed", note="Demo"
    )
    with pytest.raises(IntegrityError, match="active marker"), transaction.atomic():
        raw_panel(keeper, [b])
    assert not MarkerPanel.objects.exists()


@pytest.mark.parametrize("target", [MarkerChoice, MarkerPanel, Stain])
def test_even_detached_marker_audit_history_blocks_reversal(keeper, target):
    guard = import_module(f"catalog.migrations.{MIGRATION}").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
    record_event(
        actor=keeper,
        obj=target(pk=101),
        action=f"{target._meta.model_name}.updated",
        before={"clone": "Invented"} if target is Stain else {},
        reason="History retained",
    )
    with (
        pytest.raises(DatabaseError, match="while marker history exists"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


def write_legacy(apps, keeper, code):
    """Use the old model even with 0006 installed, as an earlier writer would."""
    old_stain = apps.get_model("catalog", "Stain")
    old_revision = apps.get_model("catalog", "StainRevision")
    with transaction.atomic():
        stain = old_stain.objects.create(code=code, name=f"Demo {code}", kind="ish", note="漢字")
        data = {
            "format": "pl.stain-revision/1",
            "stain": {
                "id": stain.pk,
                "name": stain.name,
                "code": code,
                "kind": "ish",
                "note": "漢字",
                "needs_control": False,
            },
        }
        revision = old_revision.objects.create(
            stain=stain,
            sequence=1,
            created_by_id=keeper.pk,
            data=data,
            data_sha256=revisions.checksum(data),
        )
    return old_revision.objects.values().get(pk=revision.pk)


@pytest.mark.django_db(transaction=True)
def test_upgrade_keeps_legacy_bytes_restores_earlier_guards_and_refuses_to_lose_history(keeper):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    # Both the marker and turnaround branches start at 0005. The last migration
    # unapplied can belong to either branch, so select the writer at their fork.
    old = executor.loader.project_state([PREVIOUS]).apps
    try:
        executor.migrate([PREVIOUS])
        prior = write_legacy(old, keeper, "OLDER")
        MigrationExecutor(connection).migrate(heads)
        during = write_legacy(old, keeper, "OVERLAP")
        for row in (prior, during):
            assert StainRevision.objects.values().get(pk=row["id"]) == row
            stain = Stain.objects.get(pk=row["stain_id"])
            assert revisions.content(stain) == row["data"]
            assert (stain.clone, stain.supplier, stain.protocol_note, stain.retirements) == (
                "",
                "",
                "",
                0,
            )
        MigrationExecutor(connection).migrate([PREVIOUS])
        old_stain = old.get_model("catalog", "Stain")
        with (
            pytest.raises(IntegrityError, match="saved with its next revision"),
            transaction.atomic(),
        ):
            old_stain.objects.filter(pk=prior["stain_id"]).update(name="Missing revision")
        after = write_legacy(old, keeper, "AFTER")
        MigrationExecutor(connection).migrate(heads)
        assert StainRevision.objects.values().get(pk=after["id"]) == after
        stain = services.update_stain(
            actor=keeper,
            stain_id=prior["stain_id"],
            expected_revision=1,
            reason="Introduce details",
            clone="Demo",
        )
        services.update_stain(
            actor=keeper,
            stain_id=stain.pk,
            expected_revision=2,
            reason="Clear details",
            clone="",
        )
        with pytest.raises(DatabaseError, match="while marker history exists"):
            MigrationExecutor(connection).migrate([PREVIOUS])
        assert ("catalog", MIGRATION) in MigrationExecutor(connection).loader.applied_migrations
        assert stain.revisions.get(sequence=2).data["format"] == "pl.stain-revision/2"
        assert stain.revisions.get(sequence=3).data_sha256 == prior["data_sha256"]
    finally:
        MigrationExecutor(connection).migrate(heads)
