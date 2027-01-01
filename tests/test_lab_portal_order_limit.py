"""A laboratory sets how long a portal order may wait for a case before it counts as late."""

import secrets
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client
from core import lab_profile
from core.management.commands.seed_demo import DEMO_PORTAL_ORDER_LIMIT_DAYS
from core.models import PORTAL_ORDER_LIMIT_MAX_DAYS, AuditEvent, Lab
from portal_orders.models import PortalOrder

pytestmark = pytest.mark.django_db
FIELD = "portal_order_limit_days"
ACTION = "lab.portal_order_limit_changed"
EDIT = "lab-portal-order-limit-edit"


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Laboratory", oral_authorization_limit_days=3)


@pytest.fixture
def admin(staff):
    return staff("portal-limit-admin", "admin")


def save(actor, days, reason="Invented policy."):
    return lab_profile.save_portal_order_limit(actor=actor, days=days, reason=reason)


def token(client):
    return client.get(reverse(EDIT)).context["form"]["original_state"].value()


def test_only_an_administrator_changes_it_and_every_staff_role_reads_it(client, lab, staff, admin):
    save(admin, 1)
    client.force_login(admin)
    stale = token(client)
    portal = User.objects.create_user(
        "portal-limit-client", client=Client.objects.create(name="Example Practice")
    )
    for user in (portal, *(staff(f"limit-{role}", role) for role in ROLES if role != "admin")):
        client.force_login(user)
        if user.client_id is None:
            profile = client.get(reverse("lab-profile"))
            assert profile.context["portal_order_limit"] == "1 day"
            assert reverse(EDIT) not in profile.content.decode()
        for response in (
            client.get(reverse(EDIT)),
            client.post(reverse(EDIT), {FIELD: "2", "reason": "Test.", "original_state": stale}),
        ):
            assert response.status_code == 403 and "no-store" in response["Cache-Control"]
        with pytest.raises(PermissionDenied):
            save(user, 2)
    lab.refresh_from_db()
    assert lab.portal_order_limit_days == 1
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_it_starts_unset_and_each_change_is_in_the_history_with_its_reason(client, lab, admin):
    client.force_login(admin)
    profile = client.get(reverse("lab-profile"))
    assert profile.context["portal_order_limit"] == "" and reverse(EDIT) in profile.content.decode()
    opened = token(client)

    def submit(value, reason="Entered.", original=opened):
        return client.post(
            reverse(EDIT),
            {FIELD: value, "reason": reason, "original_state": original},
            follow=True,
        )

    for typed in ("0", "-1", str(PORTAL_ORDER_LIMIT_MAX_DAYS + 1), "2.1", "ten"):
        refused = submit(typed)
        assert FIELD in refused.context["form"].errors
        assert f'value="{typed}"' in refused.content.decode()
    assert "reason" in submit("1", reason="").context["form"].errors
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    saved = submit("1", " First limit. ")
    assert saved.redirect_chain[-1][0] == reverse("lab-profile")
    for text in (b"Portal order limit set to 1 day.", b"Portal order limit changed", b"now 1 day"):
        assert text in saved.content
    refused = submit("4", "Revised.")
    assert b"changed after you opened it" in refused.content and b'value="4"' in refused.content
    cleared = submit("", "No limit.", token(client))
    assert (
        b"1 day, cleared" in cleared.content and b"Portal order limit cleared." in cleared.content
    )
    assert {(e.before[FIELD], e.after[FIELD], e.reason) for e in lab_profile.history()} == {
        (None, 1, "First limit."),
        (1, None, "No limit."),
    }
    lab.refresh_from_db()
    assert lab.oral_authorization_limit_days == 3


def test_the_service_and_the_database_refuse_other_values(lab, admin):
    for value in (0, -1, PORTAL_ORDER_LIMIT_MAX_DAYS + 1, True, 3.0, "1"):
        with pytest.raises(ValidationError) as refused:
            save(admin, value)
        assert FIELD in refused.value.message_dict
    with pytest.raises(ValidationError, match="reason is required"):
        save(admin, 1, " ")
    with pytest.raises(IntegrityError), transaction.atomic():
        Lab.objects.update(portal_order_limit_days=0)
    assert not AuditEvent.objects.filter(action=ACTION).exists()
    guard = import_module("core.migrations.0017_lab_portal_order_limit").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
        for days in (PORTAL_ORDER_LIMIT_MAX_DAYS, None):
            save(admin, days)
            with (
                pytest.raises(DatabaseError, match="Refusing to unapply core.0017"),
                transaction.atomic(),
            ):
                cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_an_upgrade_leaves_it_unset_and_keeps_the_profile():
    assert connection.settings_dict["NAME"].startswith("test_")
    executor = MigrationExecutor(connection)
    previous = [("core", "0016_merge_assistant_reads_and_intraoperative_limit")]
    heads = executor.loader.graph.leaf_nodes()
    facts = {"name": "Example existing laboratory", "case_delay_days": 16}
    try:
        executor.migrate(previous)
        old_lab = executor.loader.project_state(previous).apps.get_model("core", "Lab")
        old_lab.objects.create(**facts)
        MigrationExecutor(connection).migrate(heads)
        assert Lab.objects.values(FIELD, *facts).get() == {FIELD: None, **facts}
    finally:
        MigrationExecutor(connection).migrate(heads)


def test_the_demonstration_has_a_marked_limit_and_one_late_order(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    client.force_login(User.objects.get(username="demo_client_services"))
    home = client.get(reverse("dashboard"))
    item = {row["key"]: row for row in home.context["figures"]}["portal_orders_past_limit"]
    assert item["count"] == item["demonstration"] == 1
    assert item["setting"] == f"{DEMO_PORTAL_ORDER_LIMIT_DAYS} days (demonstration value)"
    (late,) = client.get(item["url"]).context["page_obj"]
    assert late.pk == PortalOrder.objects.earliest("pk").pk
    # An administrator's choice stays when the demonstration is loaded again.
    save(User.objects.get(username="demo_admin"), None)
    call_command("seed_demo", verbosity=0)
    assert Lab.objects.get().portal_order_limit_days is None
