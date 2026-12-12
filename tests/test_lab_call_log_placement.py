"""Laboratories control call log placement on future issues through audited profile changes."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from accounts.models import User
from core import lab_profile
from core.concurrency import record_token
from core.models import AuditEvent, CallLogPlacement, Lab
from reports.models import ReportVersion

pytestmark = pytest.mark.django_db
FIELD = "call_log_placement"
EDIT = reverse("lab-call-log-edit")
PROFILE = reverse("lab-profile")
ACTION = lab_profile.CALL_LOG_ACTION
PREVIOUS = ("core", "0013_amendment_signed")
MIGRATION = ("core", "0014_lab_call_log_placement")


@pytest.fixture
def lab():
    return Lab.objects.create(
        name="Example Laboratory",
        fixative_limit_hours=48,
        case_delay_days=20,
        oral_authorization_limit_days=3,
    )


@pytest.fixture
def admin(staff):
    return staff("call-log-admin", "admin")


def save(actor, placement, *, reason="Synthetic policy for future reports.", expected_state=None):
    return lab_profile.save_call_log_placement(
        actor=actor, placement=placement, reason=reason, expected_state=expected_state
    )


def test_profile_shows_placement_and_audit_history_and_refuses_edits_after_undo(client, lab, admin):
    client.force_login(admin)
    profile = client.get(PROFILE)
    assert b"Do not print" in profile.content
    assert b"all authorized recipients of future reports" in profile.content
    assert EDIT.encode() in profile.content

    def token():
        return client.get(EDIT).context["form"]["original_state"].value()

    def submit(placement, reason, seen):
        return client.post(
            EDIT,
            {FIELD: placement, "reason": reason, "original_state": seen},
            follow=True,
        )

    opened = token()
    form = client.get(EDIT).context["form"]
    assert form[FIELD].value() == CallLogPlacement.OFF
    assert list(form.fields[FIELD].choices) == CallLogPlacement.choices
    for value in ("", "header", "AFTER_DIAGNOSES"):
        response = submit(value, "Example change.", opened)
        assert response.context["form"].has_error(FIELD)
        assert response.context["form"]["reason"].value() == "Example change."
    assert submit(CallLogPlacement.AFTER_DIAGNOSES, " ", opened).context["form"].has_error("reason")
    assert (
        submit(CallLogPlacement.AFTER_DIAGNOSES, "Try without token.", "")
        .context["form"]
        .has_error("original_state")
    )
    assert not AuditEvent.objects.filter(action=ACTION).exists()

    enabled = submit(CallLogPlacement.AFTER_DIAGNOSES, " Show after findings. ", opened)
    assert enabled.redirect_chain == [(PROFILE, 302)]
    assert b"Do not print, now After diagnoses" in enabled.content
    moved = submit(CallLogPlacement.BEFORE_SIGNATURE, "Change placement.", token())
    assert b"After diagnoses, now Before signature" in moved.content
    disabled = submit(CallLogPlacement.OFF, "Turn printing off.", token())
    assert b"Before signature, now Do not print" in disabled.content
    assert b"Call log on reports changed" in disabled.content

    stale = submit(CallLogPlacement.BEFORE_SIGNATURE, "Keep this input.", opened)
    assert stale.status_code == 200 and b"changed after you opened it" in stale.content
    assert stale.context["form"][FIELD].value() == CallLogPlacement.BEFORE_SIGNATURE
    assert stale.context["form"]["reason"].value() == "Keep this input."
    no_change = submit(CallLogPlacement.OFF, "Still off.", token())
    assert b"Change at least one detail" in no_change.content

    lab.refresh_from_db()
    assert (lab.call_log_placement, lab.call_log_revision) == (CallLogPlacement.OFF, 4)
    assert (lab.fixative_limit_hours, lab.case_delay_days, lab.oral_authorization_limit_days) == (
        48,
        20,
        3,
    )
    history = list(lab_profile.history())[::-1]
    assert [event.reason for event in history] == [
        "Show after findings.",
        "Change placement.",
        "Turn printing off.",
    ]
    assert [(event.before[FIELD], event.after[FIELD]) for event in history] == [
        (CallLogPlacement.OFF, CallLogPlacement.AFTER_DIAGNOSES),
        (CallLogPlacement.AFTER_DIAGNOSES, CallLogPlacement.BEFORE_SIGNATURE),
        (CallLogPlacement.BEFORE_SIGNATURE, CallLogPlacement.OFF),
    ]
    assert [event.after["call_log_revision"] for event in history] == [2, 3, 4]
    assert all(event.action == ACTION and event.actor == admin for event in history)


def test_read_only_profile_and_denied_edit_after_role_loss(
    client, lab, admin, staff, portal_user, client_org
):
    saved = save(admin, CallLogPlacement.AFTER_DIAGNOSES)
    edited_state = record_token(saved)
    cached_admin = User.objects.prefetch_related("groups").get(pk=admin.pk)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        save(cached_admin, CallLogPlacement.BEFORE_SIGNATURE, expected_state=edited_state)

    reader = staff("call-log-supervisor", "supervisor")
    client.force_login(reader)
    profile = client.get(PROFILE)
    assert profile.status_code == 200 and b"After diagnoses" in profile.content
    assert EDIT.encode() not in profile.content
    for user in (reader, admin, portal_user(client_org)):
        client.force_login(user)
        for headers in ({}, {"X-VR-Form": "1"}):
            get = client.get(EDIT, headers=headers)
            data = {
                FIELD: CallLogPlacement.OFF,
                "reason": "Change.",
                "original_state": edited_state,
            }
            post = client.post(EDIT, data, headers=headers)
            for response in (get, post):
                assert response.status_code == 403 and "no-store" in response["Cache-Control"]
        with pytest.raises(PermissionDenied):
            save(user, CallLogPlacement.OFF)
    lab.refresh_from_db()
    assert lab.call_log_placement == CallLogPlacement.AFTER_DIAGNOSES
    assert lab.call_log_revision == 2 and AuditEvent.objects.filter(action=ACTION).count() == 1


def test_unconfigured_profile_has_no_editable_fields(client, admin):
    client.force_login(admin)
    with pytest.raises(ValidationError, match="not set up"):
        save(admin, CallLogPlacement.AFTER_DIAGNOSES)
    for response in (
        client.get(EDIT),
        client.post(EDIT, {FIELD: CallLogPlacement.AFTER_DIAGNOSES}),
    ):
        assert response.context["form"] is None and b"No laboratory configured" in response.content
        assert "no-store" in response["Cache-Control"]
    assert not Lab.objects.exists() and not AuditEvent.objects.filter(action=ACTION).exists()


def test_database_constraints_and_audit_rollback(lab, admin):
    for value in (None, "", True, 1, [], "elsewhere"):
        with pytest.raises(ValidationError) as refused:
            save(admin, value)
        assert FIELD in refused.value.message_dict
    for reason in (None, "", " ", "x" * 2001, "\x00"):
        with pytest.raises(ValidationError) as refused:
            save(admin, CallLogPlacement.AFTER_DIAGNOSES, reason=reason)
        assert "reason" in refused.value.message_dict
    with patch("core.lab_profile.record_event", side_effect=RuntimeError("Test audit failure")):
        with pytest.raises(RuntimeError, match="Test audit failure"):
            save(admin, CallLogPlacement.BEFORE_SIGNATURE)
    lab.refresh_from_db()
    assert (lab.call_log_placement, lab.call_log_revision) == (CallLogPlacement.OFF, 1)
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    for change in ({FIELD: "elsewhere"}, {"call_log_revision": 0}):
        with pytest.raises(IntegrityError), transaction.atomic():
            Lab.objects.update(**change)


def test_lab_setting_revision_is_independent_and_migration_preserves_history(lab, admin):
    with connection.cursor() as cursor:
        guard = import_module("core.migrations.0014_lab_call_log_placement").REVERSE_GUARD
        cursor.execute(guard)
        save(admin, CallLogPlacement.BEFORE_SIGNATURE)
        lab_profile.save_case_delay(actor=admin, days=25, reason="Change a separate setting.")
        lab.refresh_from_db()
        assert (lab.call_log_placement, lab.call_log_revision) == (
            CallLogPlacement.BEFORE_SIGNATURE,
            2,
        )
        save(admin, CallLogPlacement.OFF)
        with (
            pytest.raises(DatabaseError, match="Refusing to unapply core.0014"),
            transaction.atomic(),
        ):
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_concurrent_edit_checks_the_token_under_lock(lab, admin, staff):
    other = staff("call-log-other-admin", "admin")
    seen = record_token(lab)
    barrier = Barrier(2)

    def edit(actor, choice):
        try:
            barrier.wait(timeout=10)
            return save(actor, choice, expected_state=seen).call_log_placement
        except ValidationError as error:
            assert "changed after you opened it" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(edit, admin, CallLogPlacement.AFTER_DIAGNOSES)
        right = pool.submit(edit, other, CallLogPlacement.BEFORE_SIGNATURE)
        results = [left.result(timeout=30), right.result(timeout=30)]
    lab.refresh_from_db()
    assert results.count(None) == 1 and lab.call_log_placement in results
    assert lab.call_log_revision == 2 and AuditEvent.objects.filter(action=ACTION).count() == 1

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            save(admin, CallLogPlacement.OFF)


@pytest.mark.django_db(transaction=True)
def test_upgrade_of_existing_profile_defaults_to_off():
    assert connection.settings_dict["NAME"].startswith("test_")
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([PREVIOUS])
        prior_app = executor.loader.project_state([PREVIOUS]).apps
        prior_app.get_model("core", "Lab").objects.create(
            name="Example existing laboratory",
            city="Exampleton",
            fixative_limit_hours=42,
            oral_authorization_limit_days=5,
            case_delay_days=21,
        )
        MigrationExecutor(connection).migrate(heads)
        lab = Lab.objects.get()
        assert (lab.call_log_placement, lab.call_log_revision) == (CallLogPlacement.OFF, 1)
        assert (lab.name, lab.city) == ("Example existing laboratory", "Exampleton")
        assert (
            lab.fixative_limit_hours,
            lab.oral_authorization_limit_days,
            lab.case_delay_days,
        ) == (
            42,
            5,
            21,
        )
        assert not AuditEvent.objects.filter(action=ACTION).exists()
    finally:
        MigrationExecutor(connection).migrate(heads)


def test_demo_defaults_to_off_and_reseed_keeps_a_visitor_change(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    call_command("seed_demo", verbosity=0)
    lab = Lab.objects.get()
    assert (lab.call_log_placement, lab.call_log_revision) == (CallLogPlacement.OFF, 1)
    limits = lab.fixative_limit_hours, lab.oral_authorization_limit_days, lab.case_delay_days
    assert all(limits) and not ReportVersion.objects.exists()
    save(User.objects.get(username="demo_admin"), CallLogPlacement.AFTER_DIAGNOSES)
    call_command("seed_demo", verbosity=0)
    lab.refresh_from_db()
    assert (lab.call_log_placement, lab.call_log_revision) == (CallLogPlacement.AFTER_DIAGNOSES, 2)
    assert (
        lab.fixative_limit_hours,
        lab.oral_authorization_limit_days,
        lab.case_delay_days,
    ) == limits
    assert AuditEvent.objects.filter(action=ACTION).count() == 1
