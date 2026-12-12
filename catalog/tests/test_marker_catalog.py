"""Synthetic marker setup, selection and history, independent of any case or report."""

import hashlib
import json
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier
from time import monotonic, sleep

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction
from django.test.utils import CaptureQueriesContext

from catalog import revisions, selectors, services
from catalog.models import MARKER_FIELDS, MarkerChoice, MarkerPanel, Stain
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

TRICKY = 'invented "text" \\ tab\tline\r\n漢字 e\u0301 \x1f \u2028 \U0001f4cb end'


def marker(keeper, code="DEMO1", kind="ihc", **details):
    return services.create_stain(
        actor=keeper, code=code, name=f"Test marker {code}", kind=kind, **details
    )


def edit(keeper, obj, reason="Test change", **fields):
    update, key = {
        Stain: (services.update_stain, "stain_id"),
        MarkerChoice: (services.update_marker_choice, "choice_id"),
        MarkerPanel: (services.update_marker_panel, "panel_id"),
    }[type(obj)]
    return update(
        actor=keeper, **{key: obj.pk}, expected_revision=obj.revision, reason=reason, **fields
    )


def check_commit():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


@pytest.fixture
def choice(keeper):
    return services.create_marker_choice(
        actor=keeper, code=" demo-a ", name=" Example wording A ", position=8
    )


@pytest.fixture
def pair(keeper):
    one = marker(keeper, clone="Demo one")
    two = marker(keeper, "DEMO2", "ish", supplier="Demo two")
    return two.revisions.get(), one.revisions.get()


@pytest.fixture
def panel(keeper, pair):
    return services.create_marker_panel(
        actor=keeper,
        code=" demo-p ",
        name=" Example panel ",
        member_revision_ids=[r.pk for r in pair],
    )


@pytest.mark.parametrize("kind", ["ihc", "ish"])
@pytest.mark.parametrize("field", MARKER_FIELDS)
def test_marker_digest_legacy_bytes_unicode_and_return_to_legacy(keeper, kind, field):
    stain = marker(keeper, kind=kind, note=TRICKY, needs_control=kind == "ish")
    first = stain.revisions.get()
    expected = {
        "format": "pl.stain-revision/1",
        "stain": {
            "id": stain.pk,
            "code": stain.code,
            "name": stain.name,
            "kind": kind,
            "needs_control": kind == "ish",
            "note": TRICKY,
        },
    }
    assert first.data == expected
    assert all(getattr(revisions.frozen(first), name) == "" for name in MARKER_FIELDS)
    changed = edit(keeper, stain, **{field: f" {TRICKY} "})
    second = selectors.current_revision(changed)
    details = {name: TRICKY if name == field else "" for name in MARKER_FIELDS}
    assert second.data == {
        "format": "pl.stain-revision/2",
        "stain": {**expected["stain"], **details},
    }
    assert getattr(selectors.stain_as_frozen(second), field) == TRICKY
    for row in (first, second):
        canonical = json.dumps(row.data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert row.data_sha256 == hashlib.sha256(canonical.encode()).hexdigest()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT catalog_stain_content(s)::text, catalog_stain_checksum(s) "
            "FROM catalog_stain s WHERE s.id = %s",
            [stain.pk],
        )
        content, digest = cursor.fetchone()
        assert json.loads(content) == second.data and digest == second.data_sha256
    retired = edit(keeper, changed, is_active=False)
    restored = edit(keeper, retired, is_active=True, is_default=True)
    assert selectors.current_revision(restored) == second
    cleared = edit(keeper, restored, **{field: ""})
    third = selectors.current_revision(cleared)
    assert third.sequence == 3 and third.pk != first.pk
    assert third.data == expected and third.data_sha256 == first.data_sha256
    assert second.reason == "Test change" and second.created_by == keeper
    check_commit()


def test_choice_captures_wording_order_and_retirement(keeper, choice):
    first = selectors.current_marker_choice(choice)
    assert (first.code, first.name, first.position) == ("DEMO-A", "Example wording A", 8)
    assert services.hold_marker_choice(first.pk) == first
    assert services.hold_marker_choice(None) is None
    other = services.create_marker_choice(actor=keeper, code="DEMO-B", name="Example B")
    renamed = edit(keeper, choice, name="New wording", position=5)
    second = selectors.current_marker_choice(renamed.pk)
    assert list(selectors.offered_marker_choices()) == [other.revisions.get(), second]
    assert first in selectors.offered_marker_choices(current=first.pk)
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_choice(first.pk)
    assert services.hold_marker_choice(first.pk, current=first) == first
    retired = edit(keeper, renamed, is_active=False, reason="  Retire wording  ")
    third = selectors.current_marker_choice(retired)
    assert not third.is_active and third.sequence == 3
    assert list(selectors.offered_marker_choices(current=first)) == [other.revisions.get(), first]
    assert services.hold_marker_choice(first.pk, current=first.pk) == first
    for stale in (second.pk, third.pk, -1, True, "1", 2**63):
        with pytest.raises(ValidationError) as caught:
            services.hold_marker_choice(stale, current=first)
        assert caught.value.code == "changed"
    event = third.audit_event
    assert event.before == second.audit_event.after
    assert event.reason == third.reason == "Retire wording"
    assert event.actor == third.created_by == keeper
    assert event.occurred_at == third.created_at
    assert first.name == "Example wording A"
    check_commit()


def test_panel_membership_is_ordered_versioned_and_audited(keeper, pair, panel):
    assert panel.code == "DEMO-P" and panel.name == "Example panel"
    first = selectors.current_marker_panel(panel)
    with CaptureQueriesContext(connection) as queries:
        offered = list(selectors.offered_marker_panels())
        assert offered == [first]
        assert tuple(row.stain_revision for row in offered[0].members.all()) == pair
    assert len(queries) == 2
    assert services.hold_marker_panel(first.pk) == (first, pair)
    members = selectors.marker_panel_members(first)
    assert [r.status for r in members] == ["current", "current"]
    assert [r.position for r in members] == [1, 2]
    assert [r.stain.kind for r in members] == ["ish", "ihc"]
    assert [r.stain.code for r in members] == ["DEMO2", "DEMO1"]
    changed = edit(keeper, panel, member_revision_ids=[r.pk for r in reversed(pair)])
    second = selectors.current_marker_panel(changed.pk)
    assert second.sequence == 2
    assert services.hold_marker_panel(second.pk) == (second, pair[::-1])
    assert list(selectors.offered_marker_panels()) == [second]
    assert second.audit_event.before == first.audit_event.after
    assert [m["stain_revision_id"] for m in second.audit_event.after["members"]] == [
        r.pk for r in reversed(pair)
    ]
    assert tuple(m.stain_revision for m in selectors.marker_panel_members(first.pk)) == pair
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_panel(first.pk)
    check_commit()


def test_member_edit_disables_the_entire_panel_until_reviewed(keeper, panel, pair):
    first = selectors.current_marker_panel(panel)
    marked = edit(keeper, pair[1].stain, is_default=True)
    assert services.hold_marker_panel(first.pk) == (first, pair)
    assert list(selectors.offered_marker_panels()) == [first]
    changed = edit(keeper, marked, protocol_note="New internal text")
    assert not selectors.offered_marker_panels().exists()
    prior, stale = selectors.marker_panel_members(first)
    assert prior.status == "current"
    assert stale.stain.protocol_note == "" and stale.status == "changed"
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_panel(first.pk)
    with pytest.raises(ValidationError, match="current revision"):
        edit(keeper, panel, name="Renamed")
    latest = selectors.current_revision(changed)
    reviewed = edit(keeper, panel, member_revision_ids=[pair[0].pk, latest.pk])
    assert services.hold_marker_panel(selectors.current_marker_panel(reviewed).pk)[1] == (
        pair[0],
        latest,
    )
    check_commit()


def test_retirement_and_restoration_require_explicit_review_even_with_same_content(
    keeper, panel, pair
):
    first = selectors.current_marker_panel(panel)
    reviewed_before = {r.pk: r.retirements for r in selectors.offered_marker_stains()}
    retired = edit(keeper, pair[0].stain, is_active=False)
    assert selectors.marker_panel_members(first)[0].status == "retired"
    assert list(selectors.offered_marker_stains()) == [pair[1]]
    assert not selectors.offered_marker_panels().exists()
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_panel(first.pk)
    restored = edit(keeper, retired, is_active=True)
    assert restored.retirements == 1 and selectors.current_revision(restored) == pair[0]
    status = selectors.marker_panel_members(first)[0]
    assert status.status == "restored" and "Active again" in status.status_label
    assert not selectors.offered_marker_panels().exists()
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_panel(first.pk)
    with pytest.raises(ValidationError, match="marker list changed"):
        edit(keeper, panel, name="Reworded")
    ids = tuple(r.pk for r in pair)
    stale = [reviewed_before[pk] for pk in ids]
    for counts in (None, stale, [1], [True, 0], [0, 1], ["1", 0]):
        with pytest.raises(ValidationError, match="marker list changed"):
            edit(keeper, panel, member_revision_ids=ids, expected_retirements=counts)
    with pytest.raises(ValidationError, match="marker list changed"):
        services.create_marker_panel(
            actor=keeper,
            name="Stale review",
            code="DEMO-S",
            member_revision_ids=ids,
            expected_retirements=stale,
        )
    assert panel.revisions.count() == 1 and MarkerPanel.objects.count() == 1
    reviewed_after = {r.pk: r.retirements for r in selectors.offered_marker_stains()}
    reviewed = edit(
        keeper,
        panel,
        member_revision_ids=ids,
        expected_retirements=[reviewed_after[pk] for pk in ids],
    )
    latest = selectors.current_marker_panel(reviewed)
    assert list(selectors.offered_marker_panels()) == [latest]
    assert services.hold_marker_panel(latest.pk) == (latest, pair)
    assert first.members.first().retirements == 0 and latest.members.first().retirements == 1
    check_commit()


def test_retire_a_panel_with_a_stale_member_without_losing_history(keeper, panel, pair):
    edit(keeper, pair[0].stain, is_active=False)
    retired = edit(keeper, panel, is_active=False)
    last = selectors.current_marker_panel(retired)
    assert not last.is_active and last.sequence == 2
    assert tuple(row.stain_revision for row in last.members.all()) == pair
    assert not selectors.offered_marker_panels().exists()
    with pytest.raises(ValidationError, match="current revision"):
        edit(keeper, retired, is_active=True)
    restored = edit(keeper, retired, is_active=True, member_revision_ids=[pair[1].pk])
    assert services.hold_marker_panel(selectors.current_marker_panel(restored).pk)[1] == (pair[1],)
    check_commit()


@pytest.mark.parametrize("field", MARKER_FIELDS)
def test_marker_detail_bounds_and_kind_changes(keeper, field):
    with pytest.raises(ValidationError, match="Clear the clone"):
        marker(keeper, kind="other", **{field: "Demo"})
    limit = Stain._meta.get_field(field).max_length
    for value in ("x" * (limit + 1), None, b"bad", "a\x00b", "a\ud800b"):
        with pytest.raises(ValidationError) as error:
            marker(keeper, **{field: value})
        assert field in error.value.message_dict
    stain = marker(keeper, **{field: "x" * limit})
    with pytest.raises(ValidationError, match="Clear the clone"):
        edit(keeper, stain, kind="special")
    assert stain.revisions.count() == 1
    changed = edit(keeper, stain, kind="other", **{field: ""})
    assert selectors.current_revision(changed).data["format"] == "pl.stain-revision/1"
    check_commit()


def test_malformed_retired_stale_or_repeated_members_reject_the_whole_panel(keeper, pair):
    ordinary = marker(keeper, "ORDINARY", "other")
    newer = edit(keeper, pair[1].stain, supplier="Demo change")
    latest_id = selectors.current_revision(newer).pk
    bad_ids = [
        None,
        [],
        "1",
        {1: True},
        [True],
        [2**63],
        [0],
        [1.1],
        ["1"],
        [[pair[0].pk]],
        [pair[0].pk, pair[0].pk],
        [pair[0].pk, ordinary.revisions.get().pk],
        [pair[1].pk],
        [pair[1].pk, latest_id],
    ]
    for ids in bad_ids:
        with pytest.raises(ValidationError) as caught:
            services.create_marker_panel(
                actor=keeper, code="INVALID", name="Test group", member_revision_ids=ids
            )
        assert "member_revision_ids" in caught.value.message_dict
    edit(keeper, pair[0].stain, is_active=False)
    with pytest.raises(ValidationError, match="current revision"):
        services.create_marker_panel(
            actor=keeper,
            code="INVALID",
            name="Test group",
            member_revision_ids=[latest_id, pair[0].pk],
        )
    assert not MarkerPanel.objects.exists()
    assert not AuditEvent.objects.filter(object_type="catalog.markerpanel").exists()


@pytest.mark.parametrize("account", ["reader", "portal_user", "removed", "inactive"])
def test_only_active_keepers_can_change_marker_lists(
    account, keeper, reader, portal_user, choice, panel, pair
):
    actor = {"reader": reader, "portal_user": portal_user}.get(account, keeper)
    if account == "removed":
        # Discarding grants cannot be hidden by the stale in-memory roles of this account.
        actor.groups.clear()
    elif account == "inactive":
        type(actor).objects.filter(pk=actor.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        services.create_marker_choice(actor=actor, code="DEMO-B", name="Other")
    with pytest.raises(PermissionDenied):
        services.create_marker_panel(
            actor=actor, code="NEW-PANEL", name="Other", member_revision_ids=[pair[0].pk]
        )
    for obj in (choice, panel, pair[1].stain):
        with pytest.raises(PermissionDenied):
            edit(actor, obj, is_active=False)
        assert obj.revisions.count() == 1
    assert AuditEvent.objects.filter(object_type__startswith="catalog.marker").count() == 2


@pytest.mark.parametrize("fixture", ["panel", "choice"])
def test_require_a_change_a_reason_and_an_available_name_keep_codes_and_check_revision(
    fixture, request, keeper, make_user, pair
):
    obj = request.getfixturevalue(fixture)
    admin = make_user("demo-admin", "admin")
    model = type(obj)

    def create(code, name):
        if model is MarkerChoice:
            return services.create_marker_choice(actor=admin, code=code, name=name)
        return services.create_marker_panel(
            actor=admin, code=code, name=name, member_revision_ids=[pair[0].pk]
        )

    with pytest.raises(ValidationError, match=services.CODE_FIXED):
        edit(keeper, obj, code="CHANGED")
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        edit(keeper, obj, name=f" {obj.name} ")
    with pytest.raises(ValidationError, match="reason is required"):
        edit(keeper, obj, reason="  ", is_active=False)
    with pytest.raises(ValidationError, match="already has this name"):
        create("OTHER", obj.name.upper())
    retired = edit(admin, obj, is_active=False)
    with pytest.raises(ValidationError, match=services.CHANGED[model]):
        edit(keeper, obj, name="Older wording")
    with pytest.raises(ValidationError, match="already uses this code"):
        create(obj.code.lower(), "Alternative")
    create("OTHER", obj.name.upper())
    with pytest.raises(ValidationError, match="already has this name"):
        edit(keeper, retired, is_active=True)
    assert retired.revisions.count() == 2
    assert retired.revisions.get(sequence=2).created_by == admin
    check_commit()


def test_audit_or_membership_failure_leaves_nothing_partial(
    keeper, choice, panel, pair, monkeypatch
):
    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic failure")

    before = AuditEvent.objects.count()
    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        for obj in (choice, panel, pair[1].stain):
            with pytest.raises(RuntimeError, match="Synthetic"):
                edit(keeper, obj, is_active=False)
    with monkeypatch.context() as patch:
        patch.setattr(services.MarkerPanelMember.objects, "bulk_create", fail)
        with pytest.raises(RuntimeError, match="Synthetic"):
            edit(keeper, panel, member_revision_ids=[pair[0].pk])
    for obj in (choice, panel, pair[1].stain):
        obj.refresh_from_db()
        assert obj.is_active and obj.revision == 1 and obj.revisions.count() == 1
    assert AuditEvent.objects.count() == before
    check_commit()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fixture", ["panel", "choice"])
def test_racing_rename_and_retirement_append_one_revision_and_audit(
    fixture, request, keeper, make_user
):
    obj = request.getfixturevalue(fixture)
    other = make_user("second-keeper", "supervisor")
    start = Barrier(2)

    def worker(actor, **change):
        try:
            start.wait(timeout=10)
            return edit(actor, obj, **change)
        except ValidationError as error:
            assert error.messages == [services.CHANGED[type(obj)]]
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(worker, keeper, name="New wording")
        b = pool.submit(worker, other, is_active=False)
        results = [a.result(timeout=30), b.result(timeout=30)]
    assert results.count(None) == 1
    obj.refresh_from_db()
    assert obj.revision == obj.revisions.count() == 2
    latest = obj.revisions.get(sequence=2)
    assert latest.created_by == (keeper if obj.is_active else other)
    assert latest.is_active == obj.is_active and latest.name == obj.name
    assert (
        AuditEvent.objects.filter(object_type=obj._meta.label_lower, object_id=str(obj.pk)).count()
        == 2
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("target", ["choice", "panel", "member", "member_changed"])
def test_selection_waits_for_and_rechecks_a_concurrent_change(target, keeper, choice, panel, pair):
    """The waiting caller already reviewed the old revision. It cannot commit a new use."""
    selected = choice if target == "choice" else panel
    revision = selected.revisions.get()
    changed = pair[0].stain if target.startswith("member") else selected
    pid = Future()

    def hold():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.set_result(cursor.fetchone()[0])
                if target == "choice":
                    services.hold_marker_choice(revision.pk)
                else:
                    services.hold_marker_panel(revision.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            if target == "member_changed":
                edit(keeper, changed, supplier="Demo update")
            else:
                edit(keeper, changed, is_active=False)
            pending = pool.submit(hold)
            waiting_pid = pid.result(timeout=10)
            deadline = monotonic() + 10
            while True:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [waiting_pid])
                if cursor.fetchone()[0]:
                    break
                assert not pending.done() and monotonic() < deadline
                sleep(0.01)
        with pytest.raises(ValidationError, match="selection changed"):
            pending.result(timeout=10)


@pytest.mark.django_db(transaction=True)
def test_writable_selection_refuses_an_earlier_snapshot(choice, panel):
    for obj, hold in (
        (choice, services.hold_marker_choice),
        (panel, services.hold_marker_panel),
    ):
        pk = obj.revisions.get().pk
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with pytest.raises(RuntimeError, match="READ COMMITTED"):
                hold(pk)


def test_holding_a_panel_locks_by_id_and_rechecks_the_displayed_digests(panel, pair, monkeypatch):
    revision = panel.revisions.get()
    assert pair[0].stain_id > pair[1].stain_id
    with CaptureQueriesContext(connection) as queries:
        assert services.hold_marker_panel(revision.pk)[1] == pair
    locks = [q["sql"] for q in queries if "FOR SHARE" in q["sql"]]
    assert len(locks) == 2
    assert 'FROM "catalog_markerpanel"' in locks[0]
    assert 'FROM "catalog_stain"' in locks[1] and 'ORDER BY "id" FOR SHARE' in locks[1]

    monkeypatch.setattr(services, "checksum", lambda data: "0" * 64)
    with pytest.raises(ValidationError, match="selection changed"):
        services.hold_marker_panel(revision.pk)
