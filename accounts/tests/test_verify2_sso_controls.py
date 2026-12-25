"""Final regression checks at the staff SSO callback and provider boundaries."""

import socket
import time
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.db import OperationalError
from django.test import Client
from django.urls import reverse
from urllib3.util import timeout as urllib_timeout

from accounts import single_sign_on as sso
from accounts.models import SingleSignOnLink

from .conftest import PASSWORD
from .test_review_sso_deployment import OIDC_SETTINGS, read_startup
from .test_review_sso_ownership import answer_link, old_link
from .test_single_sign_on import at_provider, local, password_sign_in


@pytest.mark.parametrize("resolver_seconds", [0, 12])
def test_discovery_budget_starts_before_name_resolution(
    provider, settings, monkeypatch, resolver_seconds
):
    """A local resolver returns a usable address. The TLS provider then answers normally."""
    resolve = socket.getaddrinfo
    lookup_finished = []

    def resolve_local(host, *args, **kwargs):
        assert host == "127.0.0.1"
        answer = resolve(host, *args, **kwargs)
        time.sleep(resolver_seconds)
        lookup_finished.append(time.monotonic())
        return answer

    monkeypatch.setattr(socket, "getaddrinfo", resolve_local)
    # Ruled (SSO-16): lookup can outlast the budget, but does not start a fresh one.
    if resolver_seconds > settings.OIDC_TIMEOUT_SECONDS:
        with pytest.raises(sso.ProviderUnavailable) as error:
            sso.client()
        assert error.value.step == "discovery"
    else:
        assert sso.client().server_metadata["issuer"] == settings.OIDC_ISSUER
    assert len(lookup_finished) == 1
    assert time.monotonic() - lookup_finished[0] < settings.OIDC_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("issuer", "accepted"),
    [
        ("https://identity.example.invalid/lab[west]", False),
        ("https://identity[west].example.invalid/lab", False),
        ("https://identity.example.invalid/room|west", False),
        ("https://identity.example.invalid/lab%5Bwest%5D", True),
        ("https://[2001:db8::1]/room%7Cwest", True),
    ],
)
def test_issuer_startup_checks_characters_in_their_component(issuer, accepted):
    result = read_startup("SINGLE_SIGN_ON", oidc={**OIDC_SETTINGS, "OIDC_ISSUER": issuer})
    if accepted:
        assert result.returncode == 0
    else:
        assert result.returncode != 0
        assert "RuntimeError: OIDC_ISSUER" in result.stderr


@pytest.mark.django_db
@pytest.mark.confirmation
def test_failed_claim_readback_clears_an_owners_pending_link(client, staff, provider, monkeypatch):
    """The owner's ordinary link request gets a refusal if the cache cannot confirm its write."""
    password_sign_in(client, staff)
    page = reverse("account-single-sign-on")
    start = client.post(page, {"confirm_password": PASSWORD})
    continued = client.get(start["Location"])
    callback = local(at_provider(continued.context["continue_url"]))
    assert sso.PENDING_KEY in client.session
    real_add, real_get = cache.add, cache.get
    attempted = []

    def failed_add(key, *args, **kwargs):
        if key.startswith("single_sign_on:answered:"):
            attempted.append("write")
            return False
        return real_add(key, *args, **kwargs)

    def failed_read(key, *args, **kwargs):
        if key.startswith("single_sign_on:answered:"):
            attempted.append("read")
            raise OperationalError("Synthetic cache read failure")
        return real_get(key, *args, **kwargs)

    monkeypatch.setattr(cache, "add", failed_add)
    monkeypatch.setattr(cache, "get", failed_read)
    response = client.get(callback, follow=True)
    assert attempted == ["write", "read"]
    assert response.redirect_chain == [(page, 302)]
    assert response.status_code == 200 and sso.UNAVAILABLE in response.content.decode()
    assert sso.PENDING_KEY not in client.session
    assert client.session["_auth_user_id"] == str(staff.pk)
    assert not provider.token_requests
    assert not SingleSignOnLink.objects.filter(user=staff).exists()


@pytest.mark.django_db
@pytest.mark.confirmation
def test_stale_unlink_clears_pending_when_owner_has_already_relinked(client, provider, staff):
    original = old_link(staff, provider)
    page = reverse("account-single-sign-on")
    password_sign_in(client, staff)
    old_drawn = client.get(page).context["form"]["drawn"].value()
    assert old_drawn == original.pk
    sso.unlink_own(actor=staff, drawn=old_drawn)

    # The first browser now has a fresh request waiting on its Continue page.
    assert client.post(page, {"confirm_password": PASSWORD}).status_code == 302
    assert sso.PENDING_KEY in client.session

    # The same owner completes relinking in a second browser before the stale form is sent.
    other = Client()
    password_sign_in(other, staff)
    assert answer_link(other, other.post(page, {"confirm_password": PASSWORD})).url == page
    replacement = sso.current_link(staff)
    assert replacement is not None and replacement.pk != old_drawn

    stale = client.post(page, {"drawn": old_drawn, "confirm_password": PASSWORD})
    assert stale.status_code == 200 and sso.CHANGED_MEANWHILE in stale.content.decode()
    assert sso.current_link(staff).pk == replacement.pk
    pending_remains = sso.PENDING_KEY in client.session
    assert not pending_remains


@pytest.mark.parametrize("address_count", [1, 2])
def test_each_resolved_address_can_use_the_full_connection_timeout(
    settings, monkeypatch, address_count
):
    """Each address times out in turn. No sockets are opened."""
    from unittest.mock import Mock

    import requests
    from urllib3.util import connection as pool_connection

    elapsed = 0.0
    clock = SimpleNamespace(monotonic=lambda: elapsed)
    monkeypatch.setattr(sso, "time", clock)
    monkeypatch.setattr(urllib_timeout, "time", clock)
    addresses = [("192.0.2.1", 443), ("192.0.2.2", 443)][:address_count]
    resolutions = []
    attempts = []

    def resolve(host, port, family, kind):
        assert host == "provider.example.invalid"
        resolutions.append(host)
        return [(socket.AF_INET, kind, socket.IPPROTO_TCP, "", address) for address in addresses]

    def local_socket(*args):
        sock = Mock(spec=socket.socket)

        def connect(address):
            nonlocal elapsed
            attempts.append((address, sock.settimeout.call_args.args[0]))
            # The synthetic OS reports timeout after the time its caller gave it.
            elapsed += sock.settimeout.call_args.args[0]
            raise TimeoutError("Synthetic connection timeout")

        sock.connect.side_effect = connect
        return sock

    network = SimpleNamespace(
        AF_INET=socket.AF_INET,
        AF_UNSPEC=socket.AF_UNSPEC,
        SOCK_STREAM=socket.SOCK_STREAM,
        getaddrinfo=resolve,
        socket=local_socket,
    )
    monkeypatch.setattr(pool_connection, "socket", network)
    with sso._bounded(requests.Session()) as session:
        session.trust_env = False
        with pytest.raises(requests.RequestException):
            session.get("https://provider.example.invalid/metadata")
    assert resolutions == ["provider.example.invalid"]
    # Ruled (SSO-16): each address can take the entire timeout before failover.
    assert attempts == [(address, settings.OIDC_TIMEOUT_SECONDS) for address in addresses]
    assert elapsed == address_count * settings.OIDC_TIMEOUT_SECONDS
