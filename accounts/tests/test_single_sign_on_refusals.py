"""Single sign-on's refusals (accounts.single_sign_on), each with the account linked and active so
that the only reason for the refusal is the thing under test: the ID token's checks, the request's
state, nonce and age, the provider's own errors, its discovery and keys, the deployment's settings,
and what never reaches a log, the audit history or the session. The provider is the local double
of accounts/tests/oidc_provider.py. Synthetic values only."""

import base64
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.sessions.models import Session
from django.test import Client
from django.urls import reverse
from joserfc.jwk import RSAKey

from accounts import single_sign_on as sso
from accounts.models import AccountSession, SingleSignOnLink
from accounts.single_sign_on_settings import check_settings, secure_url
from core.models import AuditEvent

from .oidc_provider import CLIENT_ID, CLIENT_SECRET
from .test_single_sign_on import (
    SUBJECT,
    at_provider,
    audit,
    link_account,
    local,
    password_sign_in,
    sign_in,
    signed_in_as,
    start,
)

pytestmark = pytest.mark.django_db

LABEL = "pat.example"
LOG = "pathology_lims.signin"
LOGIN = "account_login"
LINK_PAGE = "account-single-sign-on"


@pytest.fixture(autouse=True)
def fresh_limits(settings):
    from django.core.cache import cache

    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    cache.clear()
    yield
    cache.clear()


# --- Helpers --------------------------------------------------------------------------------------


@pytest.fixture
def linked(provider, staff, caplog):
    """The staff account linked to the provider's subject, and the sign-in log captured."""
    caplog.set_level(logging.INFO, logger=LOG)
    return SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)


def refusals(caplog):
    """The sign-in log's single sign-on refusals, as written."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOG and record.getMessage().startswith("signin.sso_refused")
    ]


def refused_line(reason):
    return f"signin.sso_refused user=<unknown> reason={reason}"


def audited_sso():
    return AuditEvent.objects.filter(action__startswith="account.single_sign_on_")


def unchanged(link):
    """The link as it was made: not used, not ended, the same identity."""
    now = SingleSignOnLink.objects.get(pk=link.pk)
    assert now.last_used_at is None
    assert now.unlinked_at is None
    assert (now.user_id, now.issuer, now.subject, now.label) == (
        link.user_id,
        link.issuer,
        link.subject,
        link.label,
    )


def assert_refused(client, response, link, caplog=None, reason=None):
    """A sign-in that signed nobody in, started no session, changed no link and audited nothing."""
    assert response.status_code == 302
    assert response["Location"] == reverse(LOGIN)
    assert signed_in_as(client) is None
    assert not AccountSession.objects.exists()
    assert not audited_sso().exists()
    unchanged(link)
    if reason is not None:
        assert refusals(caplog) == [refused_line(reason)]


def now_seconds():
    return int(time.time())


def claims(**changed):
    def apply(provider):
        provider.override = changed

    return apply


def attributes(**changed):
    def apply(provider):
        for name, value in changed.items():
            setattr(provider, name, value)

    return apply


def unpublished_key(kid):
    def apply(provider):
        provider.sign_with = RSAKey.generate_key(2048, parameters={"kid": kid})

    return apply


def stale_login(provider):
    provider.claims[SUBJECT] = {**provider.claims[SUBJECT], "auth_time": now_seconds() - 3600}


# What the provider can get wrong in an answer that is otherwise good, with the word the sign-in
# log gets for it (a fixed word, never anything the answer carried).
PROTOCOL_REFUSALS = {
    "wrong issuer": (claims(iss="https://other.example"), "id_token"),
    "wrong audience": (claims(aud="another-client"), "id_token"),
    "audience list with another client": (claims(aud=[CLIENT_ID, "another-client"]), "id_token"),
    "expired": (lambda p: claims(exp=now_seconds() - 120, iat=now_seconds() - 600)(p), "id_token"),
    "issued in the future": (
        lambda p: claims(iat=now_seconds() + 3600, exp=now_seconds() + 7200)(p),
        "id_token",
    ),
    "no expiry": (claims(exp=None), "id_token"),
    "no issue time": (claims(iat=None), "id_token"),
    "no nonce": (claims(nonce=None), "id_token"),
    "wrong nonce": (claims(nonce="not-the-nonce-sent"), "id_token"),
    "tampered signature": (attributes(tamper=True), "id_token"),
    "unpublished key, unknown key id": (unpublished_key("never-published"), "id_token"),
    "unpublished key under a published key id": (unpublished_key("key-1"), "id_token"),
    "alg none": (attributes(unsigned=True), "id_token"),
    "HS256 with the client secret": (attributes(symmetric=True), "id_token"),
    "no subject": (claims(sub=None), "id_token"),
    "oversized subject": (claims(sub="x" * 300), "subject"),
    "blank subject": (claims(sub="   "), "subject"),
    # PostgreSQL cannot store a NUL.
    "subject with a control character": (claims(sub="a\x00b"), "subject"),
    "subject that is not text": (claims(sub=248289761001), "id_token"),
    "older sign-in at the provider than asked for": (stale_login, "auth_time"),
    "issuer named by another provider in the answer": (
        attributes(answer_iss="https://other.example"),
        "issuer",
    ),
    "issuer missing where the provider says it sends one": (
        attributes(metadata_override={"authorization_response_iss_parameter_supported": True}),
        "issuer_missing",
    ),
    "cancelled at the provider": (attributes(error="access_denied"), "cancelled"),
    "login required": (attributes(error="login_required"), "cancelled"),
    "provider error": (attributes(error="server_error"), "error"),
    "token endpoint error": (attributes(token_error="invalid_grant"), "token"),
    "no ID token": (attributes(omit_id_token=True), "no_id_token"),
}
CASES = [pytest.param(*case, id=name) for name, case in PROTOCOL_REFUSALS.items()]


# --- The ID token and the answer ---------------------------------------------------------------


@pytest.mark.parametrize(("misbehave", "reason"), CASES)
def test_a_sign_in_with_a_bad_answer_signs_nobody_in(
    client, provider, linked, caplog, misbehave, reason
):
    misbehave(provider)
    sso.reset()
    response = sign_in(client)
    assert_refused(client, response, linked, caplog, reason)


@pytest.mark.parametrize(("misbehave", "reason"), CASES)
def test_a_link_with_a_bad_answer_links_nothing(client, provider, staff, caplog, misbehave, reason):
    caplog.set_level(logging.INFO, logger=LOG)
    password_sign_in(client, staff)
    misbehave(provider)
    sso.reset()
    response = link_account(client, staff, provider)
    assert response.status_code == 302
    assert response["Location"] == reverse(LINK_PAGE)
    # Still only the owner's own password sign-in.
    assert signed_in_as(client) == str(staff.pk)
    assert not SingleSignOnLink.objects.exists()
    assert not audit(staff, sso.LINKED)
    assert not audited_sso().exists()
    assert refusals(caplog) == [refused_line(reason)]


def test_the_messages_say_what_happened_without_saying_more(client, provider, linked):
    provider.error = "access_denied"
    sign_in(client)
    page = client.get(reverse(LOGIN)).content.decode()
    assert "Signing in at Example Identity was cancelled or not completed." in page
    provider.error = "server_error"
    sign_in(client)
    page = client.get(reverse(LOGIN)).content.decode()
    assert "The answer from Example Identity was not accepted. Try again." in page
    assert "server_error" not in page


def test_times_within_the_leeway_are_accepted(client, provider, linked):
    provider.override = {"exp": now_seconds() - 30, "iat": now_seconds() - 90}
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)
    client.logout()
    provider.override = {"iat": now_seconds() + 30}
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)


def test_this_client_alone_may_be_the_audience(client, provider, linked):
    provider.override = {"aud": [CLIENT_ID]}
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)


def test_the_issuer_parameter_is_accepted_when_it_names_this_provider(client, provider, linked):
    provider.answer_iss = provider.issuer
    provider.metadata_override = {"authorization_response_iss_parameter_supported": True}
    sso.reset()
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)


def test_an_old_sign_in_at_the_provider_is_refused_only_when_a_new_one_was_asked_for(
    client, provider, linked, settings
):
    stale_login(provider)
    settings.OIDC_PROMPT = ""
    sso.reset()
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)
    client.logout()
    provider.claims[SUBJECT] = {**provider.claims[SUBJECT], "auth_time": now_seconds()}
    settings.OIDC_PROMPT = "login"
    sso.reset()
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)


def test_a_sign_in_that_takes_the_provider_signature_algorithm_from_discovery_ignores_it(
    client, provider, linked, caplog
):
    provider.metadata_override = {"id_token_signing_alg_values_supported": ["HS256"]}
    provider.symmetric = True
    sso.reset()
    response = sign_in(client)
    assert_refused(client, response, linked, caplog, "id_token")
    provider.symmetric = False
    client.logout()
    # An asymmetric token still works: the algorithms the client accepts are its own.
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)


def test_checked_metadata_keeps_only_asymmetric_algorithms(provider):
    document = provider.metadata()
    for offered, expected in (
        (["HS256"], ["RS256"]),
        (["HS256", "HS384", "HS512", "none"], ["RS256"]),
        (["HS256", "ES256", "PS384"], ["PS384", "ES256"]),
        (["EdDSA"], ["EdDSA"]),
        ([], ["RS256"]),
        ("HS256", ["RS256"]),
        (None, ["RS256"]),
    ):
        kept = sso.checked_metadata({**document, "id_token_signing_alg_values_supported": offered})
        assert kept["id_token_signing_alg_values_supported"] == expected, offered
    assert sso.checked_metadata(
        {k: v for k, v in document.items() if k != "id_token_signing_alg_values_supported"}
    )["id_token_signing_alg_values_supported"] == ["RS256"]


def test_the_issuer_parameter_flag_is_true_only_when_it_is_true(provider):
    document = provider.metadata()
    for value, expected in ((True, True), ("true", False), (1, False), (None, False)):
        kept = sso.checked_metadata(
            {**document, "authorization_response_iss_parameter_supported": value}
        )
        assert kept["authorization_response_iss_parameter_supported"] is expected, value
    assert sso.checked_metadata(document)["authorization_response_iss_parameter_supported"] is False


# --- State, browser and age -----------------------------------------------------------------------


def test_the_same_answer_cannot_be_used_twice(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    assert client.get(back).status_code == 302
    assert signed_in_as(client) == str(linked.user_id)
    assert AccountSession.objects.count() == 1
    client.logout()
    replay = client.get(back)
    assert replay["Location"] == reverse(LOGIN)
    assert signed_in_as(client) is None
    assert AccountSession.objects.count() == 1
    assert refusals(caplog) == [refused_line("state")]


def test_a_replay_in_a_browser_that_never_started_it_is_refused(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    assert client.get(back).status_code == 302
    other = Client()
    replay = other.get(back)
    assert replay["Location"] == reverse(LOGIN)
    assert signed_in_as(other) is None
    assert AccountSession.objects.count() == 1
    assert refusals(caplog) == [refused_line("state")]


def test_a_changed_state_is_refused_and_uses_the_request_up(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    forged = re.sub(r"state=[^&]+", "state=forged-state-value", back)
    assert forged != back
    assert_refused(client, client.get(forged), linked, caplog, "state")
    assert sso.PENDING_KEY not in client.session
    assert client.get(back)["Location"] == reverse(LOGIN)
    assert signed_in_as(client) is None
    assert not AccountSession.objects.exists()


def test_an_answer_without_a_state_is_refused(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    bare = re.sub(r"state=[^&]+&?", "", back).rstrip("?&")
    assert "state=" not in bare
    assert_refused(client, client.get(bare), linked, caplog, "state")


def test_an_answer_taken_to_another_browser_is_refused(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    other = Client()
    assert_refused(other, other.get(back), linked, caplog, "state")
    # The browser that started it lost nothing and was not signed in either.
    assert signed_in_as(client) is None
    assert sso.PENDING_KEY in client.session


def test_a_callback_with_no_request_pending_is_refused(client, provider, linked, caplog):
    response = client.get(reverse("account-sso-callback"), {"state": "x", "code": "y"})
    assert_refused(client, response, linked, caplog, "state")


def _age_pending(client, seconds):
    session = client.session
    pending = dict(session[sso.PENDING_KEY])
    pending["started"] = float(pending["started"]) - seconds
    session[sso.PENDING_KEY] = pending
    session.save()


def test_a_request_older_than_the_limit_is_refused(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    _age_pending(client, sso.PENDING_SECONDS + 5)
    assert_refused(client, client.get(back), linked, caplog, "state")
    assert not provider.token_requests


def test_a_request_just_inside_the_limit_is_accepted(client, provider, linked):
    back = local(at_provider(start(client)))
    _age_pending(client, sso.PENDING_SECONDS - 60)
    assert client.get(back).status_code == 302
    assert signed_in_as(client) == str(linked.user_id)


def test_a_request_dated_in_the_future_is_refused(client, provider, linked, caplog):
    back = local(at_provider(start(client)))
    _age_pending(client, -3600)
    assert_refused(client, client.get(back), linked, caplog, "state")
    assert not provider.token_requests


@pytest.mark.parametrize("damage", ["purpose", "state", "started"])
def test_a_damaged_pending_request_is_refused(client, provider, linked, caplog, damage):
    back = local(at_provider(start(client)))
    session = client.session
    pending = dict(session[sso.PENDING_KEY])
    pending[damage] = {"purpose": "sign_in_as_admin", "state": "", "started": "soon"}[damage]
    session[sso.PENDING_KEY] = pending
    session.save()
    assert_refused(client, client.get(back), linked, caplog, "state")
    assert not provider.token_requests


def test_a_pending_request_that_is_not_a_request_is_refused(client, provider, linked, caplog):
    start(client)
    session = client.session
    session[sso.PENDING_KEY] = "not-a-dict"
    session.save()
    response = client.get(reverse("account-sso-callback"), {"state": "x", "code": "y"})
    assert_refused(client, response, linked, caplog, "state")


def test_a_link_answer_in_another_browser_links_nothing(client, provider, staff, caplog):
    caplog.set_level(logging.INFO, logger=LOG)
    password_sign_in(client, staff)
    response = client.post(reverse(LINK_PAGE))
    page = client.get(response["Location"]).content.decode()
    url = re.search(r'href="(https://127\.0\.0\.1:\d+/realm/authorize\?[^"]+)"', page)
    back = local(at_provider(url.group(1).replace("&amp;", "&")))
    other = Client()
    answer = other.get(back)
    assert answer["Location"] == reverse(LOGIN)
    assert signed_in_as(other) is None
    assert not SingleSignOnLink.objects.exists()
    assert not audited_sso().exists()
    assert refusals(caplog) == [refused_line("state")]


# --- The provider's discovery -----------------------------------------------------------------


def port_of(provider):
    return urlsplit(provider.issuer).port


def assert_unavailable(client, provider):
    response = client.get(reverse("account-sso-start"))
    assert response.status_code == 302
    assert response["Location"] == reverse(LOGIN)
    assert provider.authorize_requests == []
    assert sso.UNAVAILABLE in client.get(reverse(LOGIN)).content.decode()
    assert sso.PENDING_KEY not in client.session
    assert signed_in_as(client) is None


def test_a_discovery_document_naming_another_issuer_is_not_used(client, provider, linked):
    provider.metadata_override = {"issuer": "https://other.example/realm"}
    sso.reset()
    assert_unavailable(client, provider)
    assert provider.discovery_requests == 1


def test_a_discovery_answered_with_a_redirect_is_not_followed(client, provider, linked):
    provider.redirect_discovery = f"{provider.issuer}/somewhere-else"
    sso.reset()
    assert_unavailable(client, provider)
    assert provider.discovery_requests == 1


def test_a_failed_discovery_is_not_asked_again_at_once(client, provider, linked):
    provider.metadata_override = {"issuer": "https://other.example/realm"}
    sso.reset()
    assert_unavailable(client, provider)
    provider.metadata_override = {}
    client.get(reverse("account-sso-start"))
    # Within RETRY_SECONDS: no new request to the provider, the sign-in is still unavailable.
    assert provider.discovery_requests == 1
    assert provider.authorize_requests == []
    sso.reset()
    assert client.get(reverse("account-sso-start"))["Location"].startswith(provider.issuer)


@pytest.mark.parametrize("endpoint", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
def test_an_endpoint_on_another_host_is_not_used(client, provider, linked, endpoint):
    other = f"https://localhost:{port_of(provider)}/realm/elsewhere"
    provider.metadata_override = {endpoint: other}
    sso.reset()
    assert_unavailable(client, provider)


@pytest.mark.parametrize(
    "endpoint",
    ["https://evil.example/authorize", "ftp://127.0.0.1/authorize", "/authorize", "", None, 7],
)
def test_an_endpoint_that_is_not_a_secure_address_of_the_provider_is_not_used(
    client, provider, linked, endpoint
):
    provider.metadata_override = {"authorization_endpoint": endpoint}
    sso.reset()
    assert_unavailable(client, provider)


def test_a_discovery_document_that_is_not_a_document_is_not_used(provider):
    for document in (None, [], "text", 7, {}):
        assert sso.checked_metadata(document) is None, document


def test_an_endpoint_host_the_deployment_allows_is_used(client, provider, linked, settings):
    host = f"localhost:{port_of(provider)}"
    provider.metadata_override = {"token_endpoint": f"https://{host}/realm/token"}
    sso.reset()
    assert sso.checked_metadata(provider.metadata()) is None
    assert not sso.endpoint_allowed(f"https://{host}/realm/token")
    settings.OIDC_ENDPOINT_HOSTS = ["localhost"]
    sso.reset()
    assert sso.endpoint_allowed(f"https://{host}/realm/token")
    assert sso.checked_metadata(provider.metadata()) is not None
    # Never plain http, also on an allowed host and also on loopback; never another host.
    assert not sso.endpoint_allowed(f"http://{host}/realm/token")
    assert not sso.endpoint_allowed("http://other.example/token")
    assert not sso.endpoint_allowed("https://evil.example/token")
    settings.OIDC_ENDPOINT_HOSTS = ["other.example"]
    sso.reset()
    assert not sso.endpoint_allowed(f"https://{host}/realm/token")
    assert not sso.endpoint_allowed("http://other.example/token")
    assert sso.endpoint_allowed("https://other.example/token")


def test_discovery_keys_cannot_change_the_request(client, provider, linked):
    provider.metadata_override = {
        "scope": "openid admin",
        "code_challenge_method": "plain",
        "token_endpoint_auth_method": "none",
        "response_type": "token",
        "userinfo_endpoint": "https://evil.example/userinfo",
        "grant_types_supported": ["implicit"],
    }
    sso.reset()
    location = start(client)
    params = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
    assert params["code_challenge_method"] == "S256"
    assert params["scope"] == "openid profile email"
    assert params["response_type"] == "code"
    assert params["prompt"] == "login"
    # The token request still went with the configured method (the double demands HTTP Basic).
    client.get(local(at_provider(location)))
    assert signed_in_as(client) == str(linked.user_id)
    assert provider.token_requests[-1]["code_verifier"]


def test_the_kept_discovery_keys_are_the_ones_the_client_uses(provider):
    kept = sso.checked_metadata(
        {**provider.metadata(), "scope": "x", "token_endpoint_auth_method": "none"}
    )
    assert set(kept) <= set(sso.METADATA_KEYS)
    assert "scope" not in kept and "token_endpoint_auth_method" not in kept


# --- The provider's keys ----------------------------------------------------------------------


def test_keys_answered_with_a_redirect_are_not_followed(client, provider, linked):
    provider.redirect_keys = f"{provider.issuer}/somewhere-else"
    response = sign_in(client)
    assert response.status_code == 302
    assert response["Location"] == reverse(LOGIN)
    assert signed_in_as(client) is None
    assert not AccountSession.objects.exists()
    assert not audited_sso().exists()
    assert provider.key_requests == 1
    unchanged(linked)


def test_rotated_keys_are_fetched_again_and_the_old_key_stops_working(
    client, provider, linked, caplog
):
    old = provider.key
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)
    asked = provider.key_requests
    client.logout()
    provider.rotate()
    sign_in(client)
    assert signed_in_as(client) == str(linked.user_id)
    assert provider.key_requests > asked
    client.logout()
    # A token signed with the key the provider no longer publishes is refused.
    provider.sign_with = old
    response = sign_in(client)
    assert response["Location"] == reverse(LOGIN)
    assert signed_in_as(client) is None
    assert AccountSession.objects.count() == 2
    assert refusals(caplog) == [refused_line("id_token")]


# --- The deployment's settings -----------------------------------------------------------------

GOOD = {
    "issuer": "https://login.example.org/realm",
    "scopes": ["openid", "profile", "email"],
    "auth_method": "client_secret_basic",
    "prompt": "login",
    "hosts": ["login.example.org", "keys.example.org"],
}


def test_good_settings_pass():
    check_settings(**GOOD)
    check_settings(**{**GOOD, "prompt": "", "hosts": [], "auth_method": "client_secret_post"})
    check_settings(**{**GOOD, "prompt": "login consent select_account"})
    # Plain http only for a provider on this machine, and only with DEBUG on.
    check_settings(**{**GOOD, "issuer": "http://localhost:8080/realm", "debug": True})
    check_settings(**{**GOOD, "issuer": "http://127.0.0.1:8080/realm", "debug": True})
    for issuer in ("http://localhost:8080/realm", "http://127.0.0.1:8080/realm"):
        with pytest.raises(RuntimeError, match="OIDC_ISSUER"):
            check_settings(**{**GOOD, "issuer": issuer})


@pytest.mark.parametrize(
    "bad",
    [
        {"issuer": "http://login.example.org/realm"},
        {"issuer": "http://localhost.example.org/realm"},
        {"issuer": "http://127.0.0.1.example.org/realm"},
        {"issuer": "https://login.example.org/realm?tenant=1"},
        {"issuer": "https://login.example.org/realm#section"},
        {"issuer": "https://login.example.org/" + "a" * 260},
        {"issuer": "ftp://login.example.org/realm"},
        {"issuer": "login.example.org/realm"},
        {"issuer": "https://user-info@login.example.org/realm"},
        {"issuer": ""},
        {"scopes": ["profile", "email"]},
        {"scopes": []},
        {"auth_method": "none"},
        {"auth_method": "private_key_jwt"},
        {"auth_method": ""},
        {"prompt": "none"},
        {"prompt": "login none"},
        {"prompt": "create"},
        {"hosts": ["not a host"]},
        {"hosts": ["login.example.org/path"]},
        {"hosts": ["https://login.example.org"]},
        {"hosts": ["login.example.org:8443"]},
        {"hosts": ["-bad.example.org"]},
        {"hosts": ["bad..example.org"]},
        {"hosts": ["login.example.org", ""]},
        {"hosts": ["a" * 64 + ".example.org"]},
    ],
    ids=lambda bad: next(iter(bad)) + "=" + repr(next(iter(bad.values())))[:40],
)
def test_bad_settings_stop_the_application_from_starting(bad):
    with pytest.raises(RuntimeError):
        check_settings(**{**GOOD, **bad})


@pytest.mark.parametrize(
    "url",
    [
        "https://user-info@login.example.org/",
        "https://user-info:@login.example.org/",
        "https://@login.example.org/",
        "https://login.example.org/a#fragment",
        "ftp://login.example.org/",
        "http://login.example.org/",
        "http://127.0.0.1.example.org/",
        "http://localhost.example.org/",
        "https:///path",
        "//login.example.org/",
        "/path",
        "login.example.org",
        "https://login.example.org:notaport/",
        "https://login.example.org/" + "a" * 2100,
        "",
        None,
        7,
        ["https://login.example.org/"],
    ],
)
def test_secure_url_refuses(url):
    assert not secure_url(url)


def issuer_passes(issuer):
    try:
        check_settings(**{**GOOD, "issuer": issuer})
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize(
    "accepted",
    [
        lambda: secure_url("https://login.example.org/a#"),
        lambda: issuer_passes("https://login.example.org/realm#"),
        lambda: issuer_passes("https://login.example.org/realm?"),
    ],
    ids=["secure_url empty fragment", "issuer empty fragment", "issuer empty query"],
)
def test_an_empty_fragment_or_query_is_still_a_fragment_or_query(accepted):
    assert not accepted()


@pytest.mark.parametrize(
    "url",
    ["https://login.example.org/", "https://login.example.org:8443/realm/token?x=1"],
)
def test_secure_url_accepts(url):
    assert secure_url(url)


@pytest.mark.parametrize(
    "url", ["http://localhost/", "http://localhost:8080/realm", "http://127.0.0.1:8080/realm"]
)
def test_plain_http_on_loopback_only_where_allowed(url):
    assert not secure_url(url)
    assert secure_url(url, loopback=True)


@pytest.mark.parametrize(
    "url",
    [
        "https://login example.org/realm",
        "https://login.example.org/realm name",
        "https://login.example.org/réalm",
        "https://login.example.org/realm%zz",
        "https://login.example.org/\tab",
    ],
)
def test_an_address_with_characters_a_url_cannot_hold_is_refused(url):
    assert not secure_url(url)
    assert not issuer_passes(url)


# --- What never leaves the application ----------------------------------------------------------


def test_the_client_secret_the_subject_and_the_label_never_reach_a_log_the_audit_or_the_session(
    client, provider, staff, caplog
):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger=LOG)
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    secret_forms = (CLIENT_SECRET, basic)
    person_forms = (SUBJECT, LABEL)
    urls = []
    sessions = []

    # Link (the owner's account), sign in, a sign in refused for the token, a deactivated account.
    password_sign_in(client, staff)
    link_account(client, staff, provider)
    assert SingleSignOnLink.objects.filter(user=staff, unlinked_at__isnull=True).exists()
    sessions.append(dict(client.session))
    client.logout()

    location = start(client)
    urls.append(location)
    sessions.append(dict(client.session))
    assert client.get(local(at_provider(location))).status_code == 302
    assert signed_in_as(client) == str(staff.pk)
    sessions.append(dict(client.session))
    client.logout()

    provider.tamper = True
    location = start(client)
    urls.append(location)
    client.get(local(at_provider(location)))
    sessions.append(dict(client.session))
    assert signed_in_as(client) is None
    provider.tamper = False

    staff.is_active = False
    staff.save()
    location = start(client)
    urls.append(location)
    client.get(local(at_provider(location)))
    sessions.append(dict(client.session))
    assert signed_in_as(client) is None

    # The page the person reads after a refusal.
    pages = client.get(reverse(LOGIN)).content.decode()

    # Every audit event of the account, and every session this browser had.
    events = list(AuditEvent.objects.all())
    assert {e.action for e in events} >= {sso.LINKED, sso.SIGNED_IN, sso.REFUSED_ACTION}
    payloads = [f"{e.action} {e.before} {e.after} {e.reason}" for e in events]
    stored = [str(row.get_decoded()) for row in Session.objects.all()]

    logged = []
    for record in caplog.records:
        logged.append(record.getMessage())
        if record.exc_info:
            logged.append(logging.Formatter().formatException(record.exc_info))
        if record.exc_text:
            logged.append(record.exc_text)
    assert any(line.startswith("signin.success") for line in logged)
    assert any(line == refused_line("id_token") for line in logged)

    for text in (*urls, pages, *map(str, sessions), *stored, *payloads, *logged):
        for needle in secret_forms:
            assert needle not in text
    for text in (*payloads, *logged):
        for needle in person_forms:
            assert needle not in text
    # The person's claims were kept where the owner sees them: the link, nowhere else.
    link = SingleSignOnLink.objects.get(user=staff)
    assert (link.subject, link.label) == (SUBJECT, LABEL)


def test_the_secret_is_not_in_the_authorize_url_or_the_pending_request(client, provider, linked):
    location = start(client)
    assert CLIENT_SECRET not in location
    assert "client_secret" not in location
    assert CLIENT_SECRET not in str(dict(client.session))
    assert all("client_secret" not in request for request in provider.authorize_requests)
    client.get(local(at_provider(location)))
    # It went to the token endpoint in the Authorization header only, never in the form.
    assert all(CLIENT_SECRET not in str(form) for form in provider.token_requests)
    assert all("client_secret" not in form for form in provider.token_requests)


def test_a_refused_sign_in_logs_one_line_without_the_person_or_the_answer(
    client, provider, linked, caplog
):
    provider.override = {"aud": "another-client"}
    sign_in(client)
    lines = [r.getMessage() for r in caplog.records if r.name == LOG]
    assert lines == [refused_line("id_token")]
    # No account is named for an identity that was refused before any account was looked up.
    assert linked.user.username not in lines[0]
    assert "another-client" not in lines[0]
