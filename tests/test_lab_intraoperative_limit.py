"""Configure the optional intraoperative reporting target on the laboratory profile."""

import secrets
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from accounts.models import User
from core import lab_profile
from core.models import INTRAOPERATIVE_REPORT_MAX_MINUTES, AuditEvent, Lab

pytestmark = pytest.mark.django_db
FIELD = "intraoperative_report_minutes"
ACTION = lab_profile.INTRAOPERATIVE_REPORT_ACTION
EDIT = reverse("lab-intraoperative-limit-edit")


@pytest.fixture
def admin(staff):
    return staff("consultation-target-admin", "admin")


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Laboratory", case_delay_days=7)


def test_admin_can_set_and_clear_with_a_reason(client, admin, lab, staff, portal_user, client_org):
    client.force_login(admin)
    profile = client.get(reverse("lab-profile"))
    assert profile.context["intraoperative_report_limit"] == ""
    assert b'Edit<span class="visually-hidden"> intraoperative report limit' in profile.content

    def form():
        return client.get(EDIT).context["form"]

    def submit(minutes, original, reason=" Set local timing target. "):
        return client.post(
            EDIT, {FIELD: minutes, "reason": reason, "original_state": original}, follow=True
        )

    first = form()["original_state"].value()
    for invalid in ("0", "-1", "1.5", str(INTRAOPERATIVE_REPORT_MAX_MINUTES + 1), "five"):
        assert FIELD in submit(invalid, first).context["form"].errors
    assert "reason" in submit("1", first, " ").context["form"].errors
    assert "original_state" in submit("1", "").context["form"].errors
    assert b"Not set, now 1 minute" in submit("1", first).content
    stale = submit("19", first, "Keep this reason.")
    assert b"changed after you opened it" in stale.content
    assert b'value="19"' in stale.content and b"Keep this reason." in stale.content
    assert b"Change at least one detail" in submit("1", form()["original_state"].value()).content
    assert b"1 minute, cleared" in submit("", form()["original_state"].value()).content
    assert form()[FIELD].value() is None
    fresh = form()["original_state"].value()
    admin.groups.clear()
    for reader in (
        admin,
        staff("consultation-target-supervisor", "supervisor"),
        portal_user(client_org),
    ):
        client.force_login(reader)
        assert EDIT not in client.get(reverse("lab-profile")).content.decode()
        for response in (client.get(EDIT), submit("2", fresh)):
            assert response.status_code == 403 and "no-store" in response["Cache-Control"]

    lab.refresh_from_db()
    assert lab.intraoperative_report_minutes is None and lab.case_delay_days == 7
    events = list(lab_profile.history())
    assert [(event.actor, event.action, event.reason) for event in events] == [
        (admin, ACTION, "Set local timing target."),
        (admin, ACTION, "Set local timing target."),
    ]
    assert [(event.before, event.after) for event in events] == [
        ({FIELD: 1}, {FIELD: None}),
        ({FIELD: None}, {FIELD: 1}),
    ]


def test_service_and_database_enforce_bounds_and_recheck_authority(admin, lab, monkeypatch):
    def save(minutes, reason="Synthetic target"):
        return lab_profile.save_intraoperative_report_limit(
            actor=admin, minutes=minutes, reason=reason
        )

    for invalid in (False, 0, -1, 1.1, "4", INTRAOPERATIVE_REPORT_MAX_MINUTES + 1):
        with pytest.raises(ValidationError):
            save(invalid)
    with pytest.raises(ValidationError, match="reason"):
        save(9, "  ")
    with pytest.raises(IntegrityError), transaction.atomic():
        Lab.objects.filter(pk=lab.pk).update(intraoperative_report_minutes=0)

    def failing_audit(**kwargs):
        raise RuntimeError("synthetic error")

    with monkeypatch.context() as patch:
        patch.setattr(lab_profile, "record_event", failing_audit)
        with pytest.raises(RuntimeError, match="synthetic"):
            save(9)
    lab.refresh_from_db()
    assert lab.intraoperative_report_minutes is None
    assert not AuditEvent.objects.filter(action=ACTION).exists()

    migration = import_module("core.migrations.0015_lab_intraoperative_report_limit")
    with connection.cursor() as cursor:
        cursor.execute(migration.REVERSE_GUARD)
        for value in (INTRAOPERATIVE_REPORT_MAX_MINUTES, None):
            save(value)
            with (
                pytest.raises(DatabaseError, match="Refusing to unapply core.0015"),
                transaction.atomic(),
            ):
                cursor.execute(migration.REVERSE_GUARD)

    stale_actor = User.objects.prefetch_related("groups").get(pk=admin.pk)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        lab_profile.save_intraoperative_report_limit(
            actor=stale_actor, minutes=12, reason="Synthetic target"
        )


@pytest.mark.django_db(transaction=True)
def test_upgrade_leaves_target_unset_and_preserves_profile():
    assert connection.settings_dict["NAME"].startswith("test_")
    executor = MigrationExecutor(connection)
    previous = [("core", "0014_lab_call_log_placement")]
    heads = executor.loader.graph.leaf_nodes()
    facts = {
        "name": "Example existing laboratory",
        "city": "Exampleton",
        "fixative_limit_hours": 43,
        "oral_authorization_limit_days": 5,
        "case_delay_days": 16,
        "call_log_placement": "after_diagnoses",
        "call_log_revision": 2,
    }
    try:
        executor.migrate(previous)
        old_lab = executor.loader.project_state(previous).apps.get_model("core", "Lab")
        old_lab.objects.create(**facts)
        MigrationExecutor(connection).migrate(heads)
        assert Lab.objects.values(FIELD, *facts).get() == {FIELD: None, **facts}
        assert not AuditEvent.objects.filter(action=ACTION).exists()
    finally:
        MigrationExecutor(connection).migrate(heads)


def test_demo_starts_unset_and_reseeding_retains_a_choice(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    lab = Lab.objects.get()
    assert lab.intraoperative_report_minutes is None
    lab_profile.save_intraoperative_report_limit(
        actor=User.objects.get(username="demo_admin"), minutes=12, reason="Synthetic target"
    )
    call_command("seed_demo", verbosity=0)
    lab.refresh_from_db()
    assert lab.intraoperative_report_minutes == 12
    assert AuditEvent.objects.filter(action=ACTION).count() == 1
