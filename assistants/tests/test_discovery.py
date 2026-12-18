"""OAuth discovery and public token requests use the configured lab, never the browser."""

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.http import HttpResponse
from django.test import Client as Browser
from django.test import RequestFactory
from django.utils import timezone

from assistants import base
from assistants.middleware import AUTHORIZE, MACHINE_PATHS, ProtocolBoundaryMiddleware
from assistants.models import Activity, Client, Connection, Credential, Policy

from .helpers import account

ISSUER = "https://lab.example"
RESOURCE = ISSUER + "/mcp"
PROTECTED = "/.well-known/oauth-protected-resource/mcp"
SERVER = "/.well-known/oauth-authorization-server"
TOKEN = "/oauth/token"
FORM = "application/x-www-form-urlencoded"

pytestmark = pytest.mark.django_db


@pytest.fixture
def browser(db, settings):
    settings.PUBLIC_URL = ISSUER
    return Browser(enforce_csrf_checks=True)


@pytest.fixture
def enabled(browser):
    user = account("reader", "client_services")
    Policy.objects.create(is_enabled=True, changed_by=user, roles=["client_services"])
    return user


def test_addresses_absent_by_default_or_without_https_issuer(browser, settings):
    for path in (PROTECTED, SERVER, TOKEN, "/mcp", "/oauth/authorize"):
        response = browser.post(path, secure=True)
        assert response.status_code == 404
        assert "no-store" in response["Cache-Control"]
    assert not Policy.objects.exists()
    user = account("owner")
    Policy.objects.create(is_enabled=True, changed_by=user)
    for address in ("http://lab.example", "", "https://lab.example/path", "https://"):
        settings.PUBLIC_URL = address
        for path in (PROTECTED, SERVER, TOKEN, "/mcp", "/oauth/authorize"):
            assert browser.get(path, secure=True).status_code == 404
    settings.PUBLIC_URL = ISSUER
    assert browser.get(SERVER, secure=True).status_code == 200


def test_switching_off_makes_every_address_absent_again(browser, enabled):
    assert browser.get(SERVER, secure=True).status_code == 200
    Policy.objects.update(is_enabled=False)
    for path in (PROTECTED, SERVER, TOKEN, "/mcp", "/oauth/authorize"):
        assert browser.get(path, secure=True).status_code == 404


def test_metadata_describes_only_the_supported_flow(browser, enabled):
    resource = browser.get(PROTECTED, secure=True)
    assert resource.json() == {
        "resource": RESOURCE,
        "authorization_servers": [ISSUER],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["mcp:read"],
    }
    server = browser.get(SERVER, secure=True)
    assert server.json() == {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/oauth/authorize",
        "token_endpoint": ISSUER + TOKEN,
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["mcp:read"],
        "code_challenge_methods_supported": ["S256"],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": True,
    }
    for response in (resource, server):
        assert "no-store" in response["Cache-Control"]
        assert not response.cookies
    assert browser.post(SERVER, secure=True).status_code == 405
    assert browser.get(TOKEN, secure=True).status_code == 405


def test_only_a_single_utf8_form_is_accepted(browser, enabled, settings):
    settings.SECURE_SSL_REDIRECT = False
    assert browser.get(PROTECTED).status_code == 403
    assert browser.post(TOKEN).status_code == 403
    assert browser.post(TOKEN, secure=True).status_code == 415
    assert browser.post(TOKEN, secure=True, headers={"Origin": "null"}).status_code == 403
    for body in (b"code=%ff", b"code=%00", b"code=%", b"code=one&code=two", b"x=" + b"y" * 17000):
        answer = browser.post(TOKEN, body, FORM, secure=True)
        assert answer.status_code == 400
        assert answer.json() == {"error": "invalid_request"}
        assert "no-store" in answer["Cache-Control"]


def _machine(path, *, policy_on=True, cookie="sessionid=synthetic; csrftoken=synthetic"):
    """What the next layer of the stack sees after the boundary middleware."""
    seen = {}

    def get_response(request):
        seen["cookies"] = dict(request.COOKIES)
        seen["header"] = request.META.get("HTTP_COOKIE")
        return HttpResponse("ok")

    request = RequestFactory().get(path, secure=True, HTTP_COOKIE=cookie)
    request.COOKIES = {"sessionid": "synthetic", "csrftoken": "synthetic"}
    return ProtocolBoundaryMiddleware(get_response)(request), seen


def test_cookies_are_dropped_on_machine_paths_but_kept_for_the_consent_screen(enabled):
    assert AUTHORIZE not in MACHINE_PATHS
    for path in sorted(MACHINE_PATHS):
        response, seen = _machine(path)
        assert response.status_code == 200
        assert seen == {"cookies": {}, "header": None}
        assert "no-store" in response["Cache-Control"]
    response, seen = _machine(AUTHORIZE)
    assert response.status_code == 200
    assert seen["cookies"] == {"sessionid": "synthetic", "csrftoken": "synthetic"}
    assert seen["header"]
    other, seen = _machine("/lab/assistants/")
    assert (
        other.status_code == 200
        and seen["cookies"]
        and "no-store" not in other.get("Cache-Control", "")
    )


def test_a_signed_in_browser_is_not_recognized_on_a_machine_path(enabled, settings):
    settings.SECURE_SSL_REDIRECT = False
    signed_in = Browser(enforce_csrf_checks=True)
    signed_in.force_login(enabled)
    assert signed_in.get(SERVER, secure=True).status_code == 200
    assert not signed_in.get(SERVER, secure=True).cookies
    unauthenticated = signed_in.post(
        "/mcp", {}, "application/json", secure=True, headers={"Accept": "application/json"}
    )
    assert unauthenticated.status_code == 401
    assert not Activity.objects.filter(account=enabled).exists()


def test_the_middleware_answers_404_without_calling_the_application(db, settings):
    def forbidden(request):
        raise AssertionError("the application must not see the request")

    middleware = ProtocolBoundaryMiddleware(forbidden)
    settings.PUBLIC_URL = ISSUER
    for path in (*MACHINE_PATHS, AUTHORIZE):  # no policy row: off
        assert middleware(RequestFactory().get(path, secure=True)).status_code == 404
    Policy.objects.create(is_enabled=True, changed_by=account("owner"))
    for address in ("", "http://lab.example", "lab.example", "https://lab.example/x"):
        settings.PUBLIC_URL = address
        for path in (*MACHINE_PATHS, AUTHORIZE):
            response = middleware(RequestFactory().get(path, secure=True))
            assert response.status_code == 404 and "no-store" in response["Cache-Control"]


def test_code_exchange_and_refresh_are_bound_to_the_approved_request(browser, enabled):
    mismatch = "mcp:take_ticket"
    callback = "https://reader.example/approve?screen=lab"
    client = Client.objects.create(
        client_id="registered", name="Reader", redirect_uris=[callback], changed_by=enabled
    )
    connection = Connection.objects.create(
        user=enabled,
        client_id=client.client_id,
        client_name=client.name,
        registration=client,
        redirect_uri=callback,
        resource=RESOURCE,
        tools=["whoami"],
        expires_at=timezone.now() + timedelta(days=1),
        password_digest=base.password_digest(enabled),
    )
    code, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    Credential.objects.create(
        connection=connection,
        kind=Credential.Kind.CODE,
        digest=hashlib.sha256(code.encode()).hexdigest(),
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("="),
        expires_at=timezone.now() + timedelta(minutes=1),
    )
    approval = {
        "client_id": client.client_id,
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": callback,
        "resource": RESOURCE,
    }

    def send(fields):
        reply = browser.post(TOKEN, urlencode(fields), FORM, secure=True)
        assert "no-store" in reply["Cache-Control"]
        assert not reply.cookies
        return reply.json()

    for changes, error in [
        ({"grant_type": "password"}, "unsupported_grant_type"),
        ({"scope": "more"}, "invalid_scope"),
        ({"scope": mismatch}, "invalid_scope"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
        ({"client_secret": "unused"}, "invalid_request"),
        ({"redirect_uri": callback + "s"}, "invalid_grant"),
        ({"code_verifier": ""}, "invalid_request"),
    ]:
        assert send(approval | changes) == {"error": error}

    tokens = send(approval | {"scope": "mcp:read"})
    assert tokens["scope"] == "mcp:read"
    assert tokens["token_type"] == "Bearer"
    assert 0 < tokens["expires_in"] <= 900
    refresh = {
        "client_id": client.client_id,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": RESOURCE,
    }
    assert send(refresh | {"scope": mismatch}) == {"error": "invalid_scope"}
    assert send(refresh | {"scope": "mcp:read mcp:read"}) == {"error": "invalid_scope"}
    renewed = send(refresh | {"scope": "mcp:read"})
    assert renewed["scope"] == "mcp:read"
    assert tokens["access_token"] != renewed["access_token"]
    assert tokens["refresh_token"] != renewed["refresh_token"]
    assert send(refresh) == {"error": "invalid_grant"}
    connection.refresh_from_db()
    assert connection.ended_at
    # The used code stays refused once the connection has ended.
    assert send(approval) == {"error": "invalid_grant"}
    history = str(list(Activity.objects.values()))
    for secret in (code, verifier, tokens["access_token"], tokens["refresh_token"]):
        assert secret not in history
