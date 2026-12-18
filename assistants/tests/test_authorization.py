"""Synthetic grants, with no browser, metadata requests or external clients."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.acting import close_access
from accounts.models import CompromisedPassword, User
from assistants import authorization, base, clients, registry
from assistants.models import Activity, Client, Connection, Credential, Policy
from clients.models import Client as Organization
from core import demo
from core.models import AuditEvent, SecondFactorRule

from .helpers import CALLBACK, RESOURCE, account, challenge, waiting

pytestmark = pytest.mark.django_db

ISSUER = "https://lab.example"
CLIENT = "example-reader"
VERIFIER = "synthetic.verifier~for-the_example_reader." * 2


@pytest.fixture
def choice(settings):
    settings.PUBLIC_URL = ISSUER
    settings.ASSISTANT_DEMO_CLIENTS = ()
    user = account("reader", "client_services")
    policy = Policy.objects.create(
        is_enabled=True, roles=["client_services"], revision=3, changed_by=user
    )
    Client.objects.create(
        client_id=CLIENT,
        name="Example Assistant",
        redirect_uris=[CALLBACK, CALLBACK + "-two"],
        changed_by=user,
    )
    resolved = clients.resolve(CLIENT, policy)
    return {
        "user": user,
        "client": resolved,
        "challenge": challenge(VERIFIER),
        "redirect_uri": CALLBACK,
        "tools": registry.offer(user, policy, resolved).tools,
        "expected_revision": policy.revision,
    }


def exchange(code, **changes):
    args = dict(client_id=CLIENT, resource=RESOURCE, verifier=VERIFIER, redirect_uri=CALLBACK)
    return authorization.exchange(code=code, **(args | changes))


def renew(tokens, **changes):
    args = dict(client_id=CLIENT, resource=RESOURCE)
    return authorization.renew(refresh_token=tokens["refresh_token"], **(args | changes))


@transaction.atomic
def call(tokens):
    return authorization.authorize_call(tokens["access_token"])


@pytest.fixture
def issued(choice):
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    assert connection and tokens
    return connection, tokens


def test_approved_tools_and_content_free_history(choice):
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    connection.refresh_from_db()
    assert connection.user == choice["user"]
    assert connection.resource == RESOURCE
    assert connection.tools == list(registry.BASE_TOOLS) == list(choice["tools"])
    assert connection.case_work is False
    assert connection.last_used_at is None
    assert connection.expires_at - connection.approved_at == timedelta(days=30)
    assert tokens["expires_in"] == 900
    assert tokens["scope"] == "mcp:read" and tokens["token_type"] == "Bearer"
    raw = [code, tokens["access_token"], tokens["refresh_token"]]
    assert set(connection.credentials.values_list("digest", flat=True)) == {
        hashlib.sha256(item.encode()).hexdigest() for item in raw
    }
    assert connection.credentials.get(kind="code").used_at
    history = Activity.objects.order_by("occurred_at", "id")
    assert list(history.values_list("action", flat=True)) == ["approval", "token"]
    for row in history:
        assert row.connection == connection and row.client_name == connection.client_name
        assert row.account == row.actor == connection.user
    saved = repr(list(history.values())) + repr(list(connection.credentials.values()))
    assert all(item not in saved for item in [*raw, VERIFIER])


def test_only_the_scope_read_exists():
    assert authorization.valid_scope("mcp:read")
    for scope in ("", "mcp:read mcp:read", "mcp:write", "mcp:take_ticket", "MCP:READ", None):
        assert not authorization.valid_scope(scope)


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_revision": 2},
        {"expected_revision": "3"},
        {"redirect_uri": CALLBACK + "/"},
        {"challenge": challenge(VERIFIER) + "="},
        {"challenge": None},
        {"tools": ["unavailable"]},
        {"tools": []},
        {"tools": ["whoami", "whoami"]},
    ],
)
def test_refuse_unavailable_or_invalid_choices(choice, changes):
    assert authorization.approve(**(choice | changes)) == (None, None)
    assert not Connection.objects.exists()
    refusal = Activity.objects.get()
    assert refusal.action == "refusal" and refusal.outcome == "denied"
    assert refusal.account == choice["user"]


@pytest.mark.parametrize("change", ["inactive", "role", "registration", "name", "issuer", "off"])
def test_approval_rechecks_identity_policy_and_client(choice, settings, change):
    user = choice["user"]
    if change == "inactive":
        User.objects.filter(pk=user.pk).update(is_active=False)
    elif change == "role":
        user.groups.clear()
    elif change == "registration":
        choice["client"] = replace(choice["client"], registration_id=None)
    elif change == "name":
        Client.objects.update(name="A new name")
    elif change == "issuer":
        settings.PUBLIC_URL = ""
    else:
        Policy.objects.update(is_enabled=False)
    assert authorization.approve(**choice) == (None, None)
    assert not Connection.objects.exists()


def test_a_portal_account_cannot_connect_even_with_a_listed_role(choice):
    organization = Organization.objects.create(name="Example Clinic")
    portal = account("portal", "client_services", client=organization)
    assert authorization.approve(**(choice | {"user": portal})) == (None, None)
    assert not Connection.objects.exists()


def test_a_role_the_policy_does_not_list_cannot_connect(choice):
    other = account("biller", "billing")
    assert authorization.approve(**(choice | {"user": other})) == (None, None)
    Policy.objects.update(roles=["client_services", "billing"])
    connection, code = authorization.approve(**(choice | {"user": other}))
    assert connection.user == other and code


def test_demo_requires_an_explicit_id_on_approval_and_on_use(choice, settings):
    AuditEvent.objects.create(
        actor=choice["user"], action=demo.SEAL_ACTION, object_type="core.lab", object_id="1"
    )
    assert authorization.approve(**choice) == (None, None)
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT,)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    assert call(tokens)[2] == 0
    settings.ASSISTANT_DEMO_CLIENTS = ()
    assert call(tokens)[2] == 401
    connection.refresh_from_db()
    assert connection.ended_at


def test_metadata_host_approval_stays_ended_on_removal(choice):
    Policy.objects.update(metadata_hosts=["assistant.example"])
    client_id = "https://assistant.example/client.json"
    choice["client"] = clients.Resolved(client_id, "Example public assistant", (CALLBACK,))
    connection, code = authorization.approve(**choice)
    tokens = exchange(code, client_id=client_id)
    assert call(tokens)[2] == 0
    Policy.objects.update(metadata_hosts=[])
    assert call(tokens)[2] == 401
    Policy.objects.update(metadata_hosts=["assistant.example"])
    assert renew(tokens, client_id=client_id) is None
    connection.refresh_from_db()
    assert connection.ended_at


def test_only_the_bound_client_callback_resource_and_verifier_can_exchange_once(choice):
    connection, code = authorization.approve(**choice)
    for changes in (
        {"client_id": "other"},
        {"redirect_uri": CALLBACK + "-two"},
        {"resource": RESOURCE + "/"},
        {"verifier": VERIFIER[::-1]},
    ):
        assert exchange(code, **changes) is None
    assert connection.credentials.count() == 1
    assert exchange(code)
    assert exchange(code) is None
    assert connection.credentials.count() == 3
    refusals = Activity.objects.filter(action="token", outcome="denied", connection=connection)
    assert refusals.count() == 5


def test_an_exchange_or_renewal_for_another_scope_is_refused_without_using_the_credential(issued):
    connection, tokens = issued
    for scope in ("mcp:take_ticket", "mcp:read mcp:read", "more"):
        assert renew(tokens, scope=scope) == {"error": "invalid_scope"}
    assert not connection.credentials.get(kind=Credential.Kind.REFRESH).used_at
    assert renew(tokens, scope="mcp:read")["scope"] == "mcp:read"


@pytest.mark.parametrize("value", ["x" * 42, "x" * 129, " " * 43])
def test_matching_digest_still_requires_a_valid_verifier(choice, value):
    _, code = authorization.approve(**(choice | {"challenge": challenge(value)}))
    assert code
    assert exchange(code, verifier=value) is None


def test_code_and_access_stop_at_their_deadline(choice, monkeypatch):
    first, code = authorization.approve(**choice)
    now = first.approved_at + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: now)
    assert exchange(code) is None
    _, fresh = authorization.approve(**choice)
    tokens = exchange(fresh)
    now += timedelta(minutes=15)
    assert call(tokens)[2] == 401
    assert renew(tokens)


def test_grant_expiry_caps_access_and_renewal_does_not_extend_idle_time(issued, monkeypatch):
    connection, tokens = issued
    idle_end = connection.approved_at + timedelta(days=7)
    now = idle_end - timedelta(seconds=13)
    monkeypatch.setattr(timezone, "now", lambda: now)
    refreshed = renew(tokens)
    assert refreshed["expires_in"] == 13
    connection.refresh_from_db()
    assert connection.last_used_at is None
    now = idle_end
    assert renew(refreshed) is None
    assert call(refreshed)[2] == 401
    connection.refresh_from_db()
    assert connection.ended_at == idle_end


def test_activity_never_extends_the_approved_end(choice, monkeypatch):
    Policy.objects.update(lifetime_days=1)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    Policy.objects.update(lifetime_days=30)
    now = connection.approved_at + timedelta(days=1, seconds=-10)
    monkeypatch.setattr(timezone, "now", lambda: now)
    fresh = renew(tokens)
    assert fresh["expires_in"] == 10
    assert call(fresh)[2] == 0
    now += timedelta(seconds=10)
    assert call(fresh)[2] == 401
    assert renew(fresh) is None
    assert Activity.objects.filter(connection=connection, action="ended").count() == 1


def test_renewal_checks_client_and_resource_and_reuse_ends_every_token(issued):
    connection, tokens = issued
    assert renew(tokens, client_id="another") is None
    assert renew(tokens, resource=RESOURCE + "/") is None
    fresh = renew(tokens)
    assert fresh["refresh_token"] != tokens["refresh_token"]
    assert fresh["access_token"] != tokens["access_token"]
    assert call(fresh)[2] == 0
    assert renew(tokens) is None
    connection.refresh_from_db()
    assert connection.ended_at and connection.ended_by is None
    assert call(tokens)[2] == call(fresh)[2] == 401
    assert renew(fresh) is None
    assert Activity.objects.filter(connection=connection, action="ended").count() == 1


def test_malformed_and_unknown_inputs_are_never_recorded_as_actor_or_operation(choice):
    for value in ["", None, "z" * 43]:
        assert exchange(value) is None
        assert authorization.authorize_call(value) == (None, Policy.objects.get(), 401)
    # Nothing names an account: the requests leave only their access-log lines, so nobody on the
    # network can fill the append-only history.
    assert not Activity.objects.exists()


@pytest.mark.parametrize("change", ["inactive", "role", "marked", "second_factor", "issuer"])
def test_access_and_refresh_use_current_account_and_deployment(issued, settings, change):
    connection, tokens = issued
    person = connection.user
    if change == "inactive":
        person.is_active = False
        person.save(update_fields=["is_active"])
    elif change == "role":
        person.groups.clear()
    elif change == "marked":
        admin = User.objects.create_user("admin", "admin@example.invalid")
        CompromisedPassword.objects.create(
            user=person, marked_by=admin, reason="Synthetic mark", password=person.password
        )
    elif change == "second_factor":
        SecondFactorRule.objects.create(pk=1, staff=True)
    else:
        settings.PUBLIC_URL = "https://other.example"
    assert call(tokens)[2] == 401
    assert renew(tokens) is None
    connection.refresh_from_db()
    assert connection.calls == 0 and connection.last_used_at is None


def test_calls_share_the_current_minute_limit_across_rotation(issued, monkeypatch):
    connection, tokens = issued
    Policy.objects.update(calls_per_minute=1)
    first, policy, status = call(tokens)
    assert status == 0 and policy.calls_per_minute == 1
    assert first.calls == 1 and first.last_used_at == first.window_start
    fresh = renew(tokens)
    now = first.window_start + timedelta(seconds=59)
    monkeypatch.setattr(timezone, "now", lambda: now)
    limited, _, status = call(fresh)
    assert status == 429 and limited == connection
    assert limited.last_used_at == first.last_used_at
    now += timedelta(seconds=1)
    second, _, status = call(fresh)
    assert status == 0 and second.calls == 1 and second.last_used_at == now


def test_authorized_call_and_usage_count_share_the_callers_transaction(issued):
    connection, tokens = issued
    User.objects.filter(pk=connection.user_id).update(first_name="Updated")
    with transaction.atomic():
        current, _, status = call(tokens)
        assert status == 0 and current.user.first_name == "Updated"
        transaction.set_rollback(True)
    connection.refresh_from_db()
    assert not connection.calls and connection.last_used_at is None


def test_audit_failure_rolls_back_rotation(issued, monkeypatch):
    connection, tokens = issued

    def unavailable(*args, **kwargs):
        raise RuntimeError("Recording unavailable")

    monkeypatch.setattr(base, "record", unavailable)
    with pytest.raises(RuntimeError, match="Recording unavailable"):
        renew(tokens)
    assert connection.credentials.count() == 3
    assert not connection.credentials.get(kind=Credential.Kind.REFRESH).used_at


@pytest.mark.django_db(transaction=True)
def test_parallel_renewal_waits_then_ends_the_connection(issued):
    connection, tokens = issued
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            fresh = renew(tokens)
            assert fresh
            worker = waiting(pool, renew, tokens)
        assert worker.result(10) is None
    connection.refresh_from_db()
    assert connection.ended_at
    assert connection.credentials.count() == 5
    assert Activity.objects.filter(action="refresh", outcome="allowed").count() == 1
    assert Activity.objects.filter(action="refresh", outcome="denied").count() == 1
    assert call(fresh)[2] == 401


@pytest.mark.django_db(transaction=True)
def test_call_queued_behind_role_removal_observes_the_committed_change(issued):
    connection, tokens = issued
    with pytest.raises(RuntimeError, match="one transaction"):
        authorization.authorize_call(tokens["access_token"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            close_access([connection.user_id])
            worker = waiting(pool, call, tokens)
            connection.user.groups.clear()
        assert worker.result(10)[2] == 401


def test_a_replayed_code_ends_the_connection_and_the_tokens_it_issued(choice):
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    assert call(tokens)[2] == 0
    assert exchange(code) is None
    connection.refresh_from_db()
    assert connection.ended_at and "code was presented again" in connection.end_reason
    assert call(tokens)[2] == 401
    assert renew(tokens) is None


@pytest.mark.parametrize("change", ["reactivated", "new_password", "mark_lifted"])
def test_a_connection_stays_ended_after_the_account_recovers(issued, change):
    """As an ended session never comes back (accounts.models.User), a connection ends for good
    when its account is deactivated, given a new password or has its password marked as
    compromised after the approval, even with no call in between and the account restored."""
    from accounts.models import CompromisedPassword, Deactivation

    connection, tokens = issued
    user = User.objects.get(pk=connection.user_id)
    if change == "reactivated":
        user.is_active = False
        user.save()
        assert Deactivation.objects.filter(user_id=user.pk).exists()
        user.is_active = True
        user.save()
    elif change == "new_password":
        user.set_password("another-test-password-418!")
        user.save()
    else:
        mark = CompromisedPassword.objects.create(
            user=user, marked_by=user, reason="Seen in a breach", password=user.password
        )
        CompromisedPassword.objects.filter(pk=mark.pk).update(lifted_at=timezone.now())
    assert call(tokens)[2] == 401
    connection.refresh_from_db()
    assert connection.ended_at is not None
    assert renew(tokens) is None


def test_a_revocation_is_found_whatever_the_application_clock_says(choice, monkeypatch):
    """Revocations are compared by record, not by time: an application clock ahead of the
    database's cannot hide a deactivation made just after the approval."""
    ahead = timezone.now() + timedelta(seconds=30)
    monkeypatch.setattr(authorization.timezone, "now", lambda: ahead)
    connection, code = authorization.approve(**choice)
    tokens = exchange(code)
    monkeypatch.undo()
    user = User.objects.get(pk=connection.user_id)
    user.is_active = False
    user.save()
    user.is_active = True
    user.save()
    assert call(tokens)[2] == 401
    connection.refresh_from_db()
    assert connection.end_reason == "The account was deactivated after the approval."
