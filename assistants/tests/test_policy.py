"""Assistant access is off until an administrator makes an audited choice."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from assistants import base, policy
from assistants.models import Activity, Client, Connection, Policy
from assistants.registry import TOOLS
from clients.models import Client as Organization
from core.models import AuditEvent

from .helpers import (
    CALLBACK,
    HOST,
    ID,
    REASON,
    REGISTRATION,
    account,
    connect,
    register,
    update,
)

pytestmark = pytest.mark.django_db

POST = {
    "is_enabled": "on",
    "roles": ["supervisor"],
    "lifetime_days": "90",
    "idle_days": "30",
    "calls_per_minute": "1",
    "metadata_hosts": "Assistant.example\nassistant.example",
    "expected_revision": 0,
    "reason": REASON,
}


@pytest.fixture
def admin():
    return account("owner", "admin")


def test_removing_role_then_host_then_switch_ends_only_affected_connections(admin):
    update(admin, is_enabled=True, roles=["admin", "supervisor"], metadata_hosts=[HOST])
    supervisor = account("lab", "supervisor")
    for user in (admin, supervisor):
        connect(user)
    update(admin, roles=["admin"])
    assert list(Connection.objects.filter(ended_at=None).values_list("user", flat=True)) == [
        admin.pk
    ]
    update(admin, metadata_hosts=[])
    assert not Connection.objects.filter(ended_at=None).exists()
    registered = register(admin)
    connect(admin, registered)
    update(admin, is_enabled=False)
    update(admin, is_enabled=True)
    assert Connection.objects.filter(ended_by=admin, end_reason=REASON).count() == 3
    assert Activity.objects.filter(actor=admin, action=Activity.Action.ENDED).count() == 3


def test_a_portal_account_grant_is_ended_when_roles_are_narrowed(admin):
    update(admin, is_enabled=True, roles=["admin", "client_services"])
    organization = Organization.objects.create(name="Sample")
    portal = account("customer", "client_services", client=organization)
    row = connect(portal)
    kept = connect(admin)
    update(admin, roles=["admin"])
    assert Connection.objects.get(pk=row.pk).ended_at
    assert not Connection.objects.get(pk=kept.pk).ended_at


def test_removing_a_host_leaves_registered_assistants_connected(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    registered = register(admin)
    manual = connect(admin, registered)
    by_document = connect(admin)
    update(admin, metadata_hosts=[])
    assert Connection.objects.get(pk=by_document.pk).ended_at
    assert not Connection.objects.get(pk=manual.pk).ended_at


def test_longer_limits_do_not_revive_inactive_connections(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    stale = connect(admin, approved_at=timezone.now() - timedelta(days=8))
    fresh = connect(admin)
    update(admin, idle_days=14)
    assert Connection.objects.get(pk=stale.pk).ended_at
    assert not Connection.objects.get(pk=fresh.pk).ended_at


def test_shorter_limits_end_only_connections_already_past_them(admin):
    update(admin, is_enabled=True, roles=["admin"], idle_days=14)
    old = connect(admin, approved_at=timezone.now() - timedelta(days=10))
    new = connect(admin)
    update(admin, idle_days=7)
    assert Connection.objects.get(pk=old.pk).ended_at
    assert not Connection.objects.get(pk=new.pk).ended_at


def test_an_unchanged_save_records_nothing(admin):
    assert update(admin, is_enabled=True, roles=["admin"])
    assert not update(admin)
    assert AuditEvent.objects.filter(action=policy.POLICY_ACTION).count() == 1
    assert base.current_policy().revision == 1


def test_roles_are_stored_in_role_order_and_only_real_roles_are_accepted(admin):
    update(admin, roles=["billing", "admin", "supervisor", "admin"])
    assert base.current_policy().roles == ["admin", "supervisor", "billing"]
    for roles in (["technical"], ["Admin"], "admin", None):
        with pytest.raises((ValidationError, TypeError)):
            update(admin, roles=roles)


def test_administrator_and_expected_revision_rechecked_under_lock(admin):
    register(admin)
    with pytest.raises(ValidationError, match="changed while"):
        policy.save_policy(actor=admin, expected_revision=0, new={}, reason=REASON)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        update(admin, is_enabled=True)
    with pytest.raises(PermissionDenied):
        register(admin, client_id="another")


def test_failed_audit_rolls_back_every_end(admin, monkeypatch):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    connect(admin)

    def refuse(**kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(policy, "record_event", refuse)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        update(admin, is_enabled=False)
    assert base.current_policy().is_enabled
    assert not Connection.objects.get().ended_at
    assert not Activity.objects.exists()


@pytest.mark.confirmation
def test_settings_defaults_confirmation_bounds_and_stale_edit(admin, client):
    password = "test-confirm-policy"
    admin.set_password(password)
    admin.save(update_fields=["password"])
    client.force_login(admin)
    overview = reverse("assistants:settings")
    edit = reverse("assistants:edit")
    response = client.get(overview)
    assert response.status_code == 200 and not Policy.objects.exists()
    shown = response.context["settings"]
    assert not (shown.is_enabled or shown.roles or shown.metadata_hosts)
    assert (shown.lifetime_days, shown.idle_days, shown.calls_per_minute) == (30, 7, 60)
    assert [tool["name"] for tool in response.context["tools"]] == list(TOOLS)
    assert response.context["tools"][1]["fields"] == [
        (
            "Laboratory set-up",
            [
                "Code",
                "Name",
                "Kind of work",
                "Case number prefix",
                "Active",
                "Page in the application",
            ],
        )
    ]
    assert "Laboratory set-up:</span> Code, Name, Kind of work" in response.text
    assert "confirm_password" in client.post(edit, POST).context["form"].errors
    assert not Policy.objects.exists()
    invalid = {
        **POST,
        "confirm_password": password,
        "roles": ["invalid"],
        "idle_days": 31,
        "lifetime_days": 91,
        "calls_per_minute": 0,
        "reason": " ",
    }
    assert set(client.post(edit, invalid).context["form"].errors) == {
        "roles",
        "idle_days",
        "lifetime_days",
        "calls_per_minute",
        "reason",
    }
    assert (
        "metadata_hosts"
        in client.post(edit, {**POST, "confirm_password": password, "metadata_hosts": "*.example"})
        .context["form"]
        .errors
    )
    assert not Policy.objects.exists()
    assert client.post(edit, {**POST, "confirm_password": password}).url == overview
    stored = Policy.objects.get()
    assert stored.metadata_hosts == [HOST] and stored.roles == ["supervisor"]
    event = AuditEvent.objects.get(action=policy.POLICY_ACTION)
    assert event.actor == admin and event.reason == REASON
    assert event.before["roles"] == [] and event.after["roles"] == ["supervisor"]
    assert password not in str(event.after)
    assert not update(admin)
    stale = client.post(edit, {**POST, "confirm_password": password, "idle_days": 28})
    assert "changed while" in stale.context["form"].non_field_errors()[0]
    assert stale.context["form"]["idle_days"].value() == "28"
    assert Policy.objects.get().idle_days == 30
    assert AuditEvent.objects.filter(action=policy.POLICY_ACTION).count() == 1


def test_the_overview_lists_history_and_registrations(admin, client):
    update(admin, is_enabled=True, roles=["admin"])
    register(admin)
    client.force_login(admin)
    page = client.get(reverse("assistants:settings"))
    assert page.status_code == 200
    titles = [event.title for event in page.context["history"]]
    assert titles == ["Assistant registered", "Assistant access changed"]
    assert [row.client_id for row in page.context["registered"]] == [ID]
    assert page.context["assistant_allowed"]


def test_registration_requires_valid_addresses_before_permission(client, admin):
    client.force_login(admin)
    add = reverse("assistants:client-add")
    data = {
        **REGISTRATION,
        "redirect_uris": CALLBACK,
        "reason": REASON,
        "expected_revision": 0,
    }
    bad = {**data, "redirect_uris": "http://app.example/path"}
    assert "redirect_uris" in client.post(add, bad).context["form"].errors
    assert (
        "redirect_uris" in client.post(add, {**data, "redirect_uris": " "}).context["form"].errors
    )
    assert not Client.objects.exists()
    assert client.post(add, data).url == reverse("assistants:settings")
    assert "client_id" in client.post(add, data).context["form"].errors
    manual = Client.objects.get()
    assert manual.changed_by == admin and manual.redirect_uris == [CALLBACK]
    edit = reverse("assistants:client-edit", args=[manual.pk])
    assert client.get(edit).context["form"].fields["client_id"].disabled
    assert client.post(edit, data).context["form"].non_field_errors()


def test_a_registration_change_ends_only_the_connections_it_no_longer_allows(admin):
    update(admin, is_enabled=True, roles=["admin"])
    manual = register(admin)
    row = connect(admin, manual)
    second = connect(admin, manual)
    manual = register(admin, manual, redirect_uris=[CALLBACK, "https://example.org/other"])
    assert not Connection.objects.get(pk=row.pk).ended_at
    manual = register(admin, manual, redirect_uris=["https://example.org/other"])
    assert (
        Connection.objects.get(pk=row.pk).ended_at and Connection.objects.get(pk=second.pk).ended_at
    )
    renamed = connect(admin, manual, redirect_uri="https://example.org/other")
    manual = register(admin, manual, name="Renamed reader")
    assert Connection.objects.get(pk=renamed.pk).ended_by == admin


def test_any_registration_change_invalidates_an_open_approval_page(admin):
    update(admin, is_enabled=True, roles=["admin"])
    before = base.current_policy().revision
    manual = register(admin)
    assert base.current_policy().revision == before + 1
    assert manual.revision == 1 and manual.changed_by == admin
    register(admin, manual, name="Another name")
    assert base.current_policy().revision == before + 2


def test_registering_alone_does_not_switch_access_on(admin):
    register(admin)
    stored = Policy.objects.get()
    assert not stored.is_enabled and stored.changed_by == admin


def test_non_admin_cannot_see_or_submit_assistant_settings(client):
    client.force_login(account("reviewer", "supervisor"))
    assert client.get(reverse("assistants:settings")).status_code == 403
    for route, args in (("edit", []), ("client-add", []), ("client-edit", [44])):
        url = reverse("assistants:" + route, args=args)
        assert client.get(url).status_code == 403
        assert client.post(url, POST).status_code == 403
    assert not Client.objects.exists() and not Policy.objects.exists()


def test_disabling_and_reactivating_never_restores_a_client_connection(admin):
    update(admin, is_enabled=True, roles=["admin"], metadata_hosts=[HOST])
    manual = register(admin)
    row = connect(admin, manual)
    inactive = register(admin, manual, is_active=False)
    register(admin, inactive, is_active=True)
    assert Connection.objects.get(pk=row.pk).ended_by == admin
    assert Activity.objects.get(connection=row).action == Activity.Action.ENDED


def test_no_unlisted_roles_or_unconfirmed_flags_at_the_service(admin):
    for change in ({"roles": ["other"]}, {"is_enabled": "false"}, {"metadata_hosts": ["*.x"]}):
        with pytest.raises(ValidationError):
            update(admin, **change)
    for change in ({"lifetime_days": 0}, {"idle_days": 31}, {"calls_per_minute": True}):
        with pytest.raises(ValidationError):
            update(admin, **change)
    with pytest.raises(ValidationError):
        register(admin, is_active="yes")
    with pytest.raises(ValidationError):
        policy.save_policy(actor=admin, expected_revision=0, new={}, reason="  ")
    assert not Policy.objects.exists() and not Client.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_only_one_concurrent_first_save_and_its_audit_event_commit(admin):
    other = account("administrator", "admin")
    ready = Barrier(2)

    def submit(actor):
        try:
            draft = policy.values(base.current_policy(), policy.POLICY_FIELDS)
            ready.wait(timeout=10)
            policy.save_policy(
                actor=actor,
                expected_revision=0,
                reason=actor.username,
                new={**draft, "is_enabled": True},
            )
            return True
        except ValidationError as exc:
            assert "changed while" in exc.messages[0]
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(submit, (admin, other))) == [False, True]
    stored = Policy.objects.get()
    assert stored.revision == 1 and stored.is_enabled
    change = AuditEvent.objects.get(action=policy.POLICY_ACTION)
    assert change.reason == stored.changed_by.username and change.actor == stored.changed_by
