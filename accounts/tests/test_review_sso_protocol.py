"""Independent checks at the OIDC transport, callback and log boundaries.

The application uses Requests and the pinned Authlib code. The HTTPS test transport
answers in memory, including the provider's normal signed response. No socket is used by it.
"""

import base64
import hashlib
import json
import logging
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from django.conf import settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.urls import reverse

from accounts import single_sign_on as sso
from accounts.models import SingleSignOnLink
from core.models import AuditEvent

from .conftest import PASSWORD, SSO_SUBJECT
from .oidc_provider import CLIENT_ID, CLIENT_SECRET
from .test_single_sign_on import local, password_sign_in

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]
ISSUER = "https://identity.example.invalid/realm"
OWNER = "account-single-sign-on"
START = "account-sso-start"
CALLBACK = "account-sso-callback"


class Transport:
    def __init__(self, provider):
        self.provider = provider
        self.calls = []
        self.failure = None
        self.failed_endpoint = None
        self.responses = []
        self.used_codes = []
        self.verifiers = []

    def authorize(self, url):
        assert url.startswith(ISSUER + "/authorize?")
        params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        return local(self.provider._answer(params))

    def send(self, request, **kwargs):
        assert request.url.startswith(ISSUER + "/")
        endpoint = request.url.removeprefix(ISSUER + "/")
        self.calls.append((endpoint, kwargs.get("timeout"), kwargs.get("allow_redirects")))
        response = requests.Response()
        response.url = request.url
        response.request = request
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        if endpoint == self.failed_endpoint:
            if self.failure == "timeout":
                raise requests.Timeout("Synthetic provider timeout")
            response.status_code = 302
            response.headers["Location"] = ISSUER + "/unused"
            body = {}
        elif endpoint == ".well-known/openid-configuration":
            body = self.provider.metadata()
        elif endpoint == "jwks":
            body = {"keys": [self.provider.key.as_dict(private=False)]}
        else:
            assert endpoint == "token" and request.method == "POST"
            data = {k: v[0] for k, v in parse_qs(request.body).items()}
            if settings.OIDC_TOKEN_AUTH_METHOD == "client_secret_post":
                assert data["client_id"] == CLIENT_ID and data["client_secret"] == CLIENT_SECRET
            else:
                credentials = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
                assert request.headers["Authorization"] == "Basic " + credentials
                assert "client_secret" not in data
            grant = self.provider.codes.pop(data["code"])
            assert grant["redirect_uri"] == data["redirect_uri"]
            digest = hashlib.sha256(data["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == grant["challenge"]
            self.used_codes.append(data["code"])
            self.verifiers.append(data["code_verifier"])
            body = {
                "access_token": "synthetic-access-marker",
                "token_type": "Bearer",
                "id_token": self.provider.id_token(grant["subject"], grant["nonce"]),
            }
            self.responses.append(body.copy())
        response._content = json.dumps(body).encode()
        return response


@pytest.fixture
def transport(provider, settings, monkeypatch):
    # The author double supplies the signing key, metadata and ordinary authorization response.
    # All requests, including unexpected URLs, stop at this transport.
    provider.issuer = ISSUER
    settings.OIDC_ISSUER = ISSUER
    recorder = Transport(provider)

    def send(session, request, **kwargs):
        return recorder.send(request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", send)
    cache.clear()
    yield recorder
    cache.clear()


def open_link(staff):
    return SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject=SSO_SUBJECT)


def try_sign_in(browser, transport, **query):
    response = browser.get(reverse(START), query, secure=True)
    if response.status_code == 302 and response["Location"].startswith(ISSUER + "/authorize?"):
        return browser.get(transport.authorize(response["Location"]), secure=True)
    return response


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
def test_each_https_request_has_the_documented_transport_controls(
    client, staff, transport, settings, method
):
    settings.OIDC_TOKEN_AUTH_METHOD = method
    open_link(staff)
    assert try_sign_in(client, transport)["Location"] == "/"
    assert client.session["_auth_user_id"] == str(staff.pk)
    assert transport.calls == [
        (".well-known/openid-configuration", 10, False),
        ("token", 10, False),
        ("jwks", 10, False),
    ]


@pytest.mark.parametrize("failure", ["timeout", "redirect"])
@pytest.mark.parametrize("endpoint", [".well-known/openid-configuration", "token", "jwks"])
def test_transient_provider_failures_show_an_ordinary_page(
    client, staff, transport, endpoint, failure
):
    open_link(staff)
    transport.failed_endpoint = endpoint
    transport.failure = failure
    response = try_sign_in(client, transport)
    assert (response.status_code, response["Location"]) == (302, reverse("account_login"))
    assert "_auth_user_id" not in client.session
    assert transport.calls[-1] == (endpoint, 10, False)
    page = client.get(response["Location"], secure=True)
    assert page.status_code == 200
    notices = list(get_messages(page.wsgi_request))
    assert len(notices) == 1
    assert str(notices[0]) in (sso.UNAVAILABLE, sso.REFUSED.format(provider="Example Identity"))


@pytest.mark.parametrize("endpoint", [".well-known/openid-configuration", "token", "jwks"])
def test_provider_failure_observes_the_documented_backoff(client, staff, transport, endpoint):
    open_link(staff)
    transport.failed_endpoint = endpoint
    transport.failure = "timeout"
    first = try_sign_in(client, transport)
    assert first["Location"] == reverse("account_login")
    first_calls = list(transport.calls)
    second = try_sign_in(client, transport)
    assert second["Location"] == reverse("account_login")
    assert transport.calls == first_calls


@pytest.mark.parametrize("endpoint", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
def test_https_issuer_needs_https_endpoints_even_on_an_allowlisted_host(
    transport, provider, settings, endpoint
):
    settings.OIDC_ENDPOINT_HOSTS = ["localhost"]
    metadata = provider.metadata()
    metadata[endpoint] = "http://localhost/provider"
    assert sso.checked_metadata(metadata) is None


def finish_link(browser, transport):
    response = browser.post(reverse(OWNER), {"confirm_password": PASSWORD}, secure=True)
    page = browser.get(response["Location"], secure=True)
    return browser.get(transport.authorize(page.context["continue_url"]), secure=True)


def test_debug_link_and_sign_in_keep_exchange_credentials_out_of_logs(
    client, staff, transport, caplog
):
    caplog.set_level(logging.DEBUG)
    password_sign_in(client, staff)
    assert finish_link(client, transport)["Location"] == reverse(OWNER)
    client.logout()
    assert try_sign_in(client, transport)["Location"] == "/"
    assert len(transport.responses) == 2
    markers = {
        "client secret": [CLIENT_SECRET],
        "authorization code": transport.used_codes,
        "PKCE verifier": transport.verifiers,
        "ID token": [t["id_token"] for t in transport.responses],
        "access token": [t["access_token"] for t in transport.responses],
        "provider identity": [SSO_SUBJECT, "pat.example"],
    }
    # On failure report categories and logger names, never the secret values.
    leaks = {
        (name, record.name)
        for name, values in markers.items()
        for record in caplog.records
        if any(marker in record.getMessage() for marker in values)
    }
    assert not leaks


def test_link_sign_in_and_unlink_store_no_provider_claims_in_sessions_or_audit(
    client, staff, transport, provider
):
    label = "Cedar Axial Example"
    provider.claims[SSO_SUBJECT] = {"name": label}
    password_sign_in(client, staff)
    assert finish_link(client, transport)["Location"] == reverse(OWNER)
    snapshots = [dict(client.session)]
    client.logout()
    assert try_sign_in(client, transport)["Location"] == "/"
    snapshots.append(dict(client.session))
    link = SingleSignOnLink.objects.get(user=staff)
    assert (
        client.post(
            reverse(OWNER), {"drawn": link.pk, "confirm_password": PASSWORD}, secure=True
        ).status_code
        == 302
    )
    snapshots.append(dict(client.session))
    events = AuditEvent.objects.filter(action__in=sso.ACTIONS)
    assert set(events.values_list("action", flat=True)) == {sso.LINKED, sso.UNLINKED, sso.SIGNED_IN}
    content = repr((snapshots, list(events.values_list("before", "after", "reason"))))
    markers = [SSO_SUBJECT, label, CLIENT_SECRET, *transport.used_codes, *transport.verifiers]
    for response in transport.responses:
        markers.extend([response["access_token"], response["id_token"]])
    assert not any(marker in content for marker in markers)


@pytest.mark.parametrize(
    "target", ["https://elsewhere.invalid/x", "//elsewhere.invalid/x", "/\\elsewhere.invalid/x"]
)
def test_return_parameters_preserve_the_registered_callback_on_this_host(
    client, staff, transport, target
):
    params = {"next": target, "return": target, "return_to": target, "redirect_uri": target}
    owner = reverse(OWNER)
    callback = reverse(CALLBACK)
    password_sign_in(client, staff)
    step = client.post(owner, {"confirm_password": PASSWORD, **params}, secure=True)
    assert step["Location"] == owner + "?continue"
    page = client.get(owner, {**params, "continue": ""}, secure=True)
    url = page.context["continue_url"]
    assert parse_qs(urlsplit(url).query)["redirect_uri"] == ["https://testserver" + callback]
    answer = transport.authorize(url)
    query = {k: v[0] for k, v in parse_qs(urlsplit(answer).query).items()}
    assert client.get(callback, query | params, secure=True)["Location"] == owner
    client.logout()
    start = client.get(reverse(START), params, secure=True)
    assert parse_qs(urlsplit(start["Location"]).query)["redirect_uri"] == [
        "https://testserver" + callback
    ]
    answer = transport.authorize(start["Location"])
    query = {k: v[0] for k, v in parse_qs(urlsplit(answer).query).items()}
    assert client.get(callback, query | params, secure=True)["Location"] == "/"
    assert client.session["_auth_user_id"] == str(staff.pk)


def test_callback_is_fixed_across_a_deployments_accepted_hostnames(client, transport, settings):
    settings.ALLOWED_HOSTS = ["cedar.example.invalid", "lab-alias.example.invalid"]
    callbacks = []
    for host in settings.ALLOWED_HOSTS:
        location = client.get(reverse(START), HTTP_HOST=host, secure=True)["Location"]
        callbacks.extend(parse_qs(urlsplit(location).query)["redirect_uri"])
    assert len(set(callbacks)) == 1


def test_sign_in_help_allows_a_configured_provider_to_reuse_its_login(client, transport, settings):
    settings.OIDC_PROMPT = ""
    start = client.get(reverse(START), secure=True)
    assert "prompt" not in parse_qs(urlsplit(start["Location"]).query)
    login = client.get(reverse("account_login"), secure=True)
    assert "which always asks you to sign in there" not in login.content.decode()


def test_empty_subject_is_refused_without_a_session(client, staff, transport, provider):
    open_link(staff)
    provider.override = {"sub": ""}
    response = try_sign_in(client, transport)
    assert response["Location"] == reverse("account_login")
    assert "_auth_user_id" not in client.session
    assert not AuditEvent.objects.filter(action=sso.SIGNED_IN).exists()


def test_algorithm_filter_rejects_hmac_before_any_key_can_be_used(
    client, staff, transport, provider, monkeypatch
):
    from authlib.integrations.base_client import sync_openid
    from joserfc.errors import UnsupportedAlgorithmError

    provider.metadata_override["id_token_signing_alg_values_supported"] = ["HS256", "RS256", "none"]
    real_registry = sync_openid.JWSRegistry
    used = []

    def received_registry(*args, **kwargs):
        registry = real_registry(*args, **kwargs)
        used.append(registry)
        return registry

    monkeypatch.setattr(sync_openid, "JWSRegistry", received_registry)
    open_link(staff)
    assert try_sign_in(client, transport)["Location"] == "/"
    assert used
    for registry in used:
        assert registry.get_alg("RS256").name == "RS256"
        for alg in ("HS256", "HS384", "HS512", "none"):
            with pytest.raises(UnsupportedAlgorithmError):
                registry.get_alg(alg)


@pytest.mark.parametrize("endpoint", ["token", "jwks"])
def test_endpoint_timeout_is_reported_as_an_outage(client, staff, transport, caplog, endpoint):
    caplog.set_level(logging.INFO, logger="pathology_lims.signin")
    transport.failed_endpoint = endpoint
    transport.failure = "timeout"
    open_link(staff)
    response = try_sign_in(client, transport)
    messages = [str(message) for message in get_messages(response.wsgi_request)]
    events = [
        r.getMessage().split()[0] for r in caplog.records if r.name == "pathology_lims.signin"
    ]
    assert (messages, events) == ([sso.UNAVAILABLE], ["signin.sso_unavailable"])


def test_diagnostic_sql_logging_keeps_provider_personal_details_out(
    client, staff, transport, provider, settings, caplog
):
    # Ruled (SSO-08): asserted under the product's logging configuration (config/logging.py),
    # which keeps the django loggers, django.db.backends among them, at INFO. Django writes SQL
    # with its parameters only at DEBUG with DEBUG on; every record that reaches the root is read.
    settings.DEBUG = True
    caplog.set_level(logging.DEBUG)
    assert logging.getLogger("django.db.backends").getEffectiveLevel() > logging.DEBUG
    provider.claims[SSO_SUBJECT] = {"name": "Cedar privacy review"}
    password_sign_in(client, staff)
    assert finish_link(client, transport)["Location"] == reverse(OWNER)
    client.logout()
    assert try_sign_in(client, transport)["Location"] == "/"
    retained = [
        name
        for name, marker in (("subject", SSO_SUBJECT), ("label", "Cedar privacy review"))
        if any(marker in record.getMessage() for record in caplog.records)
    ]
    assert not retained


def test_subject_follows_oidc_ascii_identifier_contract(transport, provider):
    # Only the protocol boundary is exercised. There is no user or link in this test.
    provider.next_subject = "Cèdre"
    location, pending = sso.begin(sso.SIGN_IN, "https://testserver" + reverse(CALLBACK))
    response = transport.authorize(location)
    params = {k: v[0] for k, v in parse_qs(urlsplit(response).query).items()}
    assert sso.answered(pending, params)
    with pytest.raises(sso.Refused):
        sso.identity(pending, params)


@pytest.mark.parametrize("hour", [1, 23], ids=["0130-utc", "2330-utc"])
def test_ten_minute_window_uses_elapsed_time_at_both_review_clocks(monkeypatch, hour):
    from datetime import UTC, datetime

    fixed = datetime(2026, 12, 7, hour, 30, tzinfo=UTC)
    monkeypatch.setattr(sso.timezone, "now", lambda: fixed)
    pending = {"purpose": sso.LINK, "state": "synthetic-request-state"}
    reply = {"state": pending["state"]}
    for age, accepted in ((-1, False), (0, True), (600, True), (601, False)):
        pending["started"] = fixed.timestamp() - age
        assert sso.answered(pending, reply) is accepted


def test_discovery_uses_the_documented_total_timeout(provider, settings, monkeypatch):
    from urllib3.connectionpool import HTTPSConnectionPool

    settings.OIDC_ISSUER = ISSUER
    budgets = []

    def observe_budget(pool, method, url, **kwargs):
        timeout = kwargs["timeout"]
        budgets.append((timeout.connect_timeout, timeout.read_timeout, timeout.total))
        raise requests.Timeout("Stop before opening a socket")

    monkeypatch.setattr(HTTPSConnectionPool, "urlopen", observe_budget)
    with pytest.raises(sso.ProviderUnavailable):
        sso.client()
    assert budgets == [(10, 10, 10)]
