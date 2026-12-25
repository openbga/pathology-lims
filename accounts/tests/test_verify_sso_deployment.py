"""Independent verification of the disabled URLs, canonical callback and link clocks."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import single_sign_on as sso
from accounts.models import AccountSession, CompromisedPassword, SignInFactor, SingleSignOnLink
from core.models import AuditEvent, SecondFactorRule

from .oidc_provider import CLIENT_ID, CLIENT_SECRET
from .test_single_sign_on import at_provider, local

pytestmark = pytest.mark.django_db
OWNER = "account-single-sign-on"
START = "account-sso-start"
CALLBACK = "account-sso-callback"
ADMIN = "admin:accounts_user_single_sign_on"
ISSUER = "https://identity.example.invalid/realm"


@pytest.fixture
def auth_browser(make_user, settings, request):
    """An ordinary browser with any of the relevant account and session conditions."""
    settings.SINGLE_SIGN_ON = False
    settings.OIDC_ISSUER = settings.OIDC_CLIENT_ID = settings.OIDC_CLIENT_SECRET = ""
    browser = Client(enforce_csrf_checks=True)
    audience = request.param
    if audience == "anonymous":
        return browser, 1
    actor = make_user(
        "example-review-admin",
        "admin",
        is_staff=True,
        is_superuser=True,
        credentials_locked=audience == "shared-demo",
    )
    if audience == "waiting-for-enrolment":
        SecondFactorRule.objects.create(pk=1, staff=True)
    browser.force_login(actor)
    if audience == "compromised":
        # This live session has proved two local factors and the account has a marked password.
        AccountSession.objects.filter(user=actor).update(factor=SignInFactor.PASSWORD_AUTHENTICATOR)
        CompromisedPassword.objects.create(
            user=actor, marked_by=actor, password=actor.password, reason="Synthetic review mark"
        )
    hold = {
        "waiting-for-enrolment": "account-second-factor",
        "compromised": "account-new-password",
    }.get(audience)
    if hold:
        control = browser.get(reverse("dashboard"), secure=True)
        assert control.status_code == 302
        assert control["Location"] == reverse(hold)
    return browser, actor.pk


@pytest.mark.parametrize(
    "auth_browser",
    ["anonymous", "shared-demo", "superuser", "waiting-for-enrolment", "compromised"],
    indirect=True,
)
@pytest.mark.parametrize("route", [OWNER, START, CALLBACK, ADMIN])
def test_sso_09_disabled_address_returns_404_with_any_session_and_method(auth_browser, route):
    browser, account_id = auth_browser
    url = reverse(route, args=[account_id] if route == ADMIN else [])
    failures = []
    for method in ("GET", "HEAD", "POST", "OPTIONS", "PUT", "PATCH", "DELETE"):
        response = browser.generic(method, url, secure=True)
        if response.status_code != 404:
            failures.append((method, response.status_code, response.headers.get("Location")))
    assert failures == []


@pytest.fixture
def provider_discovery(settings, monkeypatch):
    settings.SINGLE_SIGN_ON = True
    settings.OIDC_ISSUER = ISSUER
    settings.OIDC_CLIENT_ID = CLIENT_ID
    settings.OIDC_CLIENT_SECRET = CLIENT_SECRET
    settings.ACCOUNT_RATE_LIMITS = {}

    def discovery(session, request, **kwargs):
        assert request.method == "GET"
        assert request.url == f"{ISSUER}/.well-known/openid-configuration"
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        response._content = json.dumps(
            {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": f"{ISSUER}/keys",
            }
        ).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", discovery)
    sso.reset()
    yield
    sso.reset()


@pytest.mark.parametrize("purpose", ["sign-in", "link"])
@pytest.mark.parametrize(
    ("public_url", "render_url", "hosts", "canonical"),
    [
        pytest.param(
            "https://public.example.invalid/",
            "https://render.example.invalid/",
            ["primary.example.invalid", "mirror.example.invalid", "public.example.invalid"],
            "https://public.example.invalid",
            id="explicit-public-url",
        ),
        pytest.param(
            "",
            "https://render.example.invalid/",
            ["primary.example.invalid", "mirror.example.invalid"],
            "https://render.example.invalid",
            id="render-fallback",
        ),
        pytest.param(
            "",
            "",
            ["testserver", "primary.example.invalid", "mirror.example.invalid"],
            "https://primary.example.invalid",
            id="first-non-local-allowed-host",
        ),
        pytest.param(
            "",
            "",
            ["testserver", "localhost"],
            "http://localhost:8000",
            id="local-only-fallback",
        ),
    ],
)
def test_sso_11_provider_callback_uses_the_canonical_public_address(
    provider_discovery,
    settings,
    monkeypatch,
    staff,
    purpose,
    public_url,
    render_url,
    hosts,
    canonical,
):
    settings.PUBLIC_URL = public_url
    settings.ALLOWED_HOSTS = hosts
    if render_url:
        monkeypatch.setenv("RENDER_EXTERNAL_URL", render_url)
    else:
        monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    browser = Client()
    if purpose == "link":
        browser.force_login(staff)
    for host in hosts:
        if purpose == "link":
            step = browser.post(reverse(OWNER), HTTP_HOST=host, secure=True)
            assert step.status_code == 302
            page = browser.get(step["Location"], HTTP_HOST=host, secure=True)
            assert page.status_code == 200
            url = page.context["continue_url"]
        else:
            start = browser.get(reverse(START), HTTP_HOST=host, secure=True)
            assert start.status_code == 302
            url = start["Location"]
        assert url.startswith(f"{ISSUER}/authorize?")
        expected = canonical + reverse(CALLBACK)
        assert parse_qs(urlsplit(url).query)["redirect_uri"] == [expected]
        assert browser.session[sso.PENDING_KEY]["redirect_uri"] == expected


def test_sso_11_alias_callback_expires_without_the_hosts_session_cookie(
    client, provider, settings, staff
):
    canonical_host = "primary.example.invalid"
    alias_host = "mirror.example.invalid"
    settings.PUBLIC_URL = f"https://{canonical_host}"
    settings.ALLOWED_HOSTS = [canonical_host, alias_host]
    settings.ACCOUNT_RATE_LIMITS = {}
    SingleSignOnLink.objects.create(
        user=staff, issuer=provider.issuer, subject=provider.next_subject
    )

    # Django's test client sends its cookie jar to every host. Separate clients represent a
    # browser's host-only cookies for the alias and canonical hosts.
    alias = Client()
    cookie = settings.SESSION_COOKIE_NAME
    start = alias.get(reverse(START), HTTP_HOST=alias_host, secure=True)
    assert start.status_code == 302
    assert start.cookies[cookie]["domain"] == ""
    assert cookie not in client.cookies
    answer = at_provider(start["Location"])
    parts = urlsplit(answer)
    assert (parts.scheme, parts.netloc, parts.path) == (
        "https",
        canonical_host,
        reverse(CALLBACK),
    )
    refused = client.get(local(answer), HTTP_HOST=canonical_host, secure=True, follow=True)
    assert refused.status_code == 200
    assert refused.redirect_chain == [(reverse("account_login"), 302)]
    assert sso.EXPIRED in refused.content.decode()
    assert not AccountSession.objects.filter(user=staff).exists()
    assert not provider.token_requests

    start = client.get(reverse(START), HTTP_HOST=canonical_host, secure=True)
    assert start.status_code == 302
    assert start.cookies[cookie]["domain"] == ""
    answer = at_provider(start["Location"])
    accepted = client.get(local(answer), HTTP_HOST=canonical_host, secure=True)
    assert accepted.status_code == 302
    assert accepted["Location"] == reverse("dashboard")
    assert client.session["_auth_user_id"] == str(staff.pk)
    session = AccountSession.objects.get(user=staff, ended_at__isnull=True)
    assert session.factor == SignInFactor.SINGLE_SIGN_ON
    assert len(provider.token_requests) == 1


@pytest.mark.parametrize(
    "offset",
    [
        pytest.param(timedelta(microseconds=1), id="one-microsecond-early"),
        pytest.param(timedelta(seconds=5), id="five-seconds-early"),
        pytest.param(timedelta(seconds=5, microseconds=1), id="over-five-seconds-early"),
    ],
)
def test_sso_15_database_refuses_any_link_end_before_its_start(staff, offset):
    link = SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject="date-review")
    with pytest.raises(IntegrityError, match="single_sign_on_dates_in_order"), transaction.atomic():
        SingleSignOnLink.objects.filter(pk=link.pk).update(unlinked_at=link.linked_at - offset)
    link.refresh_from_db()
    assert link.unlinked_at is None


def test_sso_15_database_accepts_a_link_ending_at_its_start(staff):
    link = SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject="instant-review")
    SingleSignOnLink.objects.filter(pk=link.pk).update(unlinked_at=link.linked_at)
    link.refresh_from_db()
    assert link.unlinked_at == link.linked_at


def database_clock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def test_sso_15_link_use_and_end_take_the_database_clock(settings, monkeypatch, staff):
    settings.OIDC_ISSUER = ISSUER
    python_clock = datetime(2000, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: python_clock)
    session_id = uuid.uuid4()
    pending = {"purpose": sso.LINK, **sso.start_link(actor=staff, session_id=session_id)}

    before_link = database_clock()
    link = sso.link(
        actor=staff,
        pending=pending,
        found=sso.Identity(ISSUER, "clock-review", ""),
        session_id=session_id,
    )
    after_link = database_clock()
    assert before_link <= link.linked_at <= after_link
    assert link.last_used_at is None

    before_use = database_clock()
    with transaction.atomic():
        account = type(staff).objects.select_for_update(no_key=True).get(pk=staff.pk)
        assert sso.signing_in(account, link.pk) == link.pk
    after_use = database_clock()
    link.refresh_from_db()
    assert before_use <= link.last_used_at <= after_use

    before_end = database_clock()
    ended = sso.unlink_own(actor=staff, drawn=link.pk)
    after_end = database_clock()
    assert before_end <= ended.unlinked_at <= after_end
    assert ended.linked_at <= ended.last_used_at <= ended.unlinked_at
    created = AuditEvent.objects.get(actor=staff, action=sso.LINKED)
    unlinked = AuditEvent.objects.get(actor=staff, action=sso.UNLINKED)
    assert before_link <= created.occurred_at <= after_link
    assert before_end <= unlinked.occurred_at <= after_end
    assert created.after["linked_at"] == ended.linked_at.isoformat()
    assert unlinked.after["unlinked_at"] == ended.unlinked_at.isoformat()
