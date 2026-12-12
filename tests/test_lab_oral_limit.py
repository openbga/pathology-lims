"""A laboratory chooses its own target for following up on written authorization."""

from importlib import import_module
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client
from core import lab_profile
from core.models import ORAL_LIMIT_MAX_DAYS, AuditEvent, Lab

pytestmark = pytest.mark.django_db
FIELD = "oral_authorization_limit_days"
ACTION = "lab.oral_authorization_limit_changed"
EDIT = "lab-oral-limit-edit"


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Reference Laboratory")


@pytest.fixture
def admin(staff):
    return staff("oral-limit-admin", "admin")


def save(actor, days, reason="Invented policy."):
    return lab_profile.save_oral_authorization_limit(actor=actor, days=days, reason=reason)


def token(client):
    return client.get(reverse(EDIT)).context["form"]["original_state"].value()


def test_admin_only_for_form_and_write_including_role_loss(client, lab, staff, admin):
    portal = User.objects.create_user(
        "oral-limit-client", client=Client.objects.create(name="Example Practice")
    )
    save(admin, 1)
    client.force_login(admin)
    stale = token(client)
    admin.groups.clear()
    for user in (portal, admin, *(staff(f"oral-{r}", r) for r in ROLES if r != "admin")):
        client.force_login(user)
        page = client.get(reverse("lab-profile"))
        if user.client_id is None and user != admin:
            assert page.context["oral_limit"] == "1 day"
            assert reverse(EDIT) not in page.content.decode()
        for response in (
            client.get(reverse(EDIT)),
            client.post(reverse(EDIT), {FIELD: "2", "reason": "Test.", "original_state": stale}),
        ):
            assert response.status_code == 403
            assert "no-store" in response["Cache-Control"]
        with pytest.raises(PermissionDenied):
            save(user, 2)
    lab.refresh_from_db()
    assert lab.oral_authorization_limit_days == 1
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_setting_starts_blank_and_tracks_changes_and_clearing(client, lab, admin):
    client.force_login(admin)
    edit = reverse(EDIT)
    profile = client.get(reverse("lab-profile"))
    assert profile.context["oral_limit"] == "" and edit in profile.content.decode()
    opened = token(client)
    for typed in ("0", "-1", "32768", "2.1", "ten"):
        refused = client.post(edit, {FIELD: typed, "reason": "Entered.", "original_state": opened})
        assert FIELD in refused.context["form"].errors
        assert f'value="{typed}"' in refused.content.decode()
    for missing in ("reason", "original_state"):
        data = {FIELD: "1", "reason": "Entered.", "original_state": opened, missing: ""}
        assert missing in client.post(edit, data).context["form"].errors
    assert not AuditEvent.objects.filter(action=ACTION).exists()

    def submit(value, reason, original):
        return client.post(
            edit, {FIELD: value, "reason": reason, "original_state": original}, follow=True
        )

    saved = submit("1", " Initial target. ", opened)
    assert saved.redirect_chain[-1][0] == reverse("lab-profile")
    assert (
        b"Not set, now 1 day" in saved.content
        and b"Oral authorization limit changed" in saved.content
    )
    refused = submit("4", "Revised target.", opened)
    assert b"changed after you opened it" in refused.content
    assert b'value="4"' in refused.content and b"Revised target." in refused.content
    assert b"Change at least one detail" in submit("1", "Again.", token(client)).content
    assert b"1 day, now 2 days" in submit("2", "New target.", token(client)).content
    result = submit("", "No target.", token(client))
    assert b"2 days, cleared" in result.content and result.context["oral_limit"] == ""
    changes = list(lab_profile.history())
    assert all(event.action == ACTION and event.actor == admin for event in changes)
    assert {(e.before[FIELD], e.after[FIELD], e.reason) for e in changes} == {
        (None, 1, "Initial target."),
        (1, 2, "New target."),
        (2, None, "No target."),
    }


def test_no_lab_no_setting_and_no_form(client, admin):
    client.force_login(admin)
    with pytest.raises(ValidationError, match="not set up"):
        save(admin, 1)
    assert b"No laboratory configured" in client.get(reverse(EDIT)).content
    assert not Lab.objects.exists()


def test_service_values_and_atomic_audit(lab, admin):
    for value in (0, -1, ORAL_LIMIT_MAX_DAYS + 1, True, False, 3.0, "1", []):
        with pytest.raises(ValidationError) as refused:
            save(admin, value)
        assert FIELD in refused.value.message_dict
    for reason in (None, "", "  "):
        with pytest.raises(ValidationError) as refused:
            save(admin, 1, reason)
        assert "reason" in refused.value.message_dict
    with patch("core.lab_profile.record_event", side_effect=RuntimeError("Audit unavailable")):
        with pytest.raises(RuntimeError):
            save(admin, 5)
    lab.refresh_from_db()
    assert lab.oral_authorization_limit_days is None
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    save(admin, ORAL_LIMIT_MAX_DAYS)
    with pytest.raises(IntegrityError), transaction.atomic():
        Lab.objects.update(oral_authorization_limit_days=0)


def test_unapply_refused_after_setting_even_if_cleared(lab, admin):
    guard = import_module("core.migrations.0008_lab_oral_authorization_limit").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
        for days in (1, None):
            save(admin, days)
            with (
                pytest.raises(DatabaseError, match="Refusing to unapply core.0008"),
                transaction.atomic(),
            ):
                cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_stronger_isolation_refused(lab, admin):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            save(admin, 1)
