"""The independent case delay setting, including the sealed demonstration."""

from importlib import import_module
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from accounts.models import User
from cases.seed import demo_cases
from core import demo, lab_profile
from core.models import CASE_DELAY_MAX_DAYS, AuditEvent, Lab
from reports.models import ReportVersion

pytestmark = pytest.mark.django_db
ACTION = "lab.case_delay_changed"
FIELD = "case_delay_days"
EDIT = reverse("lab-case-delay-edit")


@pytest.fixture
def admin(staff):
    return staff("delay-admin", "admin")


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Laboratory", oral_authorization_limit_days=7)


def save(actor, days, reason="Synthetic policy."):
    return lab_profile.save_case_delay(actor=actor, days=days, reason=reason)


def test_edit_rechecks_the_admin_and_preserves_stale_input(
    client, admin, lab, staff, portal_user, client_org
):
    client.force_login(admin)
    assert client.get(reverse("lab-profile")).context["case_delay"] == ""

    def token():
        return client.get(EDIT).context["form"]["original_state"].value()

    def submit(days, original, reason=" New limit. "):
        return client.post(
            EDIT, {FIELD: days, "reason": reason, "original_state": original}, follow=True
        )

    first = token()
    for value in ("-1", "0", "1.5", "32768", "four"):
        assert FIELD in submit(value, first).context["form"].errors
    assert "reason" in submit("1", first, "  ").context["form"].errors
    assert "original_state" in submit("1", "").context["form"].errors
    assert b"Not set, now 1 day" in submit("1", first).content
    stale = submit("40", first, "Retain this reason.")
    assert b"changed after you opened it" in stale.content
    assert b'value="40"' in stale.content and b"Retain this reason." in stale.content
    assert b"Change at least one detail" in submit("1", token()).content
    assert b"1 day, now 3 days" in submit("3", token()).content
    cleared = submit("", token())
    assert b"3 days, cleared" in cleared.content
    assert b"Case delay limit changed" in cleared.content
    fresh = token()
    admin.groups.clear()
    for user in (admin, staff("delay-reader", "supervisor"), portal_user(client_org)):
        client.force_login(user)
        assert EDIT not in client.get(reverse("lab-profile")).content.decode()
        for response in (client.get(EDIT), submit("2", fresh)):
            assert response.status_code == 403 and "no-store" in response["Cache-Control"]
        with pytest.raises(PermissionDenied):
            save(user, 2)
    lab.refresh_from_db()
    assert lab.case_delay_days is None and lab.oral_authorization_limit_days == 7
    events = list(lab_profile.history())
    assert all(e.actor == admin and e.action == ACTION and e.reason == "New limit." for e in events)
    assert [(e.before, e.after) for e in events] == [
        ({FIELD: before}, {FIELD: after}) for before, after in ((3, None), (1, 3), (None, 1))
    ]


def test_bounds_audit_rollback_and_reverse_guard(admin, lab):
    for value in (False, True, 0, -1, "5", 1.1, CASE_DELAY_MAX_DAYS + 1):
        with pytest.raises(ValidationError):
            save(admin, value)
    with pytest.raises(ValidationError):
        save(admin, 1, reason=" ")
    with (
        patch("core.lab_profile.record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        save(admin, 3)
    lab.refresh_from_db()
    assert lab.case_delay_days is None and not AuditEvent.objects.filter(action=ACTION).exists()
    with pytest.raises(IntegrityError), transaction.atomic():
        Lab.objects.update(case_delay_days=0)
    guard = import_module("core.migrations.0009_lab_case_delay").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
        for value in (CASE_DELAY_MAX_DAYS, None):
            save(admin, value)
            with (
                pytest.raises(DatabaseError, match="Refusing to unapply core.0009"),
                transaction.atomic(),
            ):
                cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_service_denies_a_stale_actor_and_stricter_isolation(admin, lab):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            save(admin, 3)
    stale = User.objects.prefetch_related("groups").get(pk=admin.pk)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        save(stale, 3)
    assert not AuditEvent.objects.filter(action=ACTION).exists()


@pytest.mark.parametrize("sealed", [True, False])
def test_demo_seeds_only_a_sealed_lab_and_retains_changes(client, monkeypatch, sealed):
    if not sealed:
        Group.objects.create(name="supervisor")
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    lab = Lab.objects.get()
    assert demo.is_sealed(lab) == sealed
    assert lab.case_delay_days == (20 if sealed else None)
    client.force_login(User.objects.get(username="demo_supervisor"))
    profile = client.get(reverse("lab-profile"))
    assert profile.context["case_delay"] == ("20 days (demonstration value)" if sealed else "")
    tables = client.get(reverse("quality-indicators")).context["tables"]
    assert not any(table.get("failed") for table in tables)
    rows = {table["key"]: table["rows"][0] for table in tables}
    example = demo_cases(["DEMO-REQ-020"])["DEMO-REQ-020"]
    assert not ReportVersion.objects.exists()
    if sealed:
        assert rows["open"]["delayed"]["count"] == 1
        assert rows["signed"]["all"]["count"] == 0
        assert rows["slides"]["rejected"]["count"] and rows["deficiencies"]["all"]["count"]
        save(User.objects.get(username="demo_admin"), None)
    else:
        assert not {"open", "signed"}.intersection(rows)
        assert rows["deficiencies"]["all"]["count"] == rows["slides"]["all"]["count"] == 0
    call_command("seed_demo", verbosity=0)
    lab.refresh_from_db()
    assert lab.case_delay_days is None
    assert AuditEvent.objects.filter(action=ACTION).count() == (2 if sealed else 0)
    assert demo_cases(["DEMO-REQ-020"])["DEMO-REQ-020"].received_at == example.received_at
