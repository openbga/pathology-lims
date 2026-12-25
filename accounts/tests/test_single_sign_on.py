"""Single sign-on for staff (accounts.single_sign_on) against a local OpenID Connect provider
(accounts/tests/oidc_provider.py): the code flow with PKCE, the checks on the ID token, linking by
the owner, signing in through allauth's own sign-in, and every refusal. No test reaches the
network: the provider runs on 127.0.0.1 in this process."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.urls import reverse

from accounts import single_sign_on as sso
from accounts.models import AccountSession, SignInEvent, SignInFactor, SingleSignOnLink
from core.models import AuditEvent

from .conftest import PASSWORD
from .oidc_provider import CLIENT_ID, CLIENT_SECRET
from .test_confirm_identity import code_for

pytestmark = pytest.mark.django_db

SUBJECT = "248289761001"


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


def at_provider(url):
    """The browser at the provider: where it is sent back to (the callback with its answer)."""
    answer = requests.get(url, allow_redirects=False, timeout=5)
    assert answer.status_code == 302, answer.status_code
    return answer.headers["Location"]


def local(url):
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def start(http, next_page=None):
    url = reverse("account-sso-start")
    if next_page is not None:
        url += "?" + urlencode({"next": next_page})
    response = http.get(url)
    assert response.status_code == 302, response.status_code
    return response["Location"]


def sign_in(http, next_page=None):
    """Start a sign-in, let the provider answer, and come back: the callback's response."""
    return http.get(local(at_provider(start(http, next_page))))


def signed_in_as(http):
    return http.session.get("_auth_user_id")


def link_account(http, user, provider, subject=SUBJECT):
    """The owner (signed in with a password) links their account to `subject`."""
    provider.next_subject = subject
    response = http.post(reverse("account-single-sign-on"))
    assert response.status_code == 302, response.content
    page = http.get(response["Location"])
    match = re.search(
        r'href="(https://127\.0\.0\.1:\d+/realm/authorize\?[^"]+)"', page.content.decode()
    )
    assert match, page.content.decode()
    url = match.group(1).replace("&amp;", "&")
    return http.get(local(at_provider(url)))


def password_sign_in(http, user):
    response = http.post(reverse("account_login"), {"login": user.username, "password": PASSWORD})
    assert response.status_code == 302, response.content
    return response


def audit(user, action):
    return list(
        AuditEvent.objects.filter(
            object_type="accounts.user", object_id=str(user.pk), action=action
        )
    )


# --- Off unless configured ------------------------------------------------------------------------


def test_nothing_answers_and_nothing_is_offered_without_configuration(client, staff, settings):
    assert not settings.SINGLE_SIGN_ON
    page = client.get(reverse("account_login"))
    assert "/accounts/single-sign-on/" not in page.content.decode()
    for name in ("account-sso-start", "account-sso-callback", "account-single-sign-on"):
        assert client.get(reverse(name)).status_code == 404
    password_sign_in(client, staff)
    assert client.get(reverse("account-single-sign-on")).status_code == 404
    assert client.post(reverse("account-single-sign-on")).status_code == 404
    assert "Single sign-on" not in client.get("/").content.decode()


# --- Signing in ----------------------------------------------------------------------------------


def test_the_sign_in_page_offers_the_provider_and_keeps_the_page_to_return_to(client, provider):
    page = client.get(reverse("account_login") + "?next=/clients/").content.decode()
    assert "Sign in with Example Identity" in page
    assert reverse("account-sso-start") + "?next=%2Fclients%2F" in page


def test_a_sign_in_uses_the_code_flow_with_pkce_state_nonce_and_prompt(client, provider):
    location = start(client)
    url = urlsplit(location)
    params = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert location.startswith(provider.issuer + "/authorize?")
    assert params["response_type"] == "code"
    assert params["client_id"] == CLIENT_ID
    assert params["code_challenge_method"] == "S256"
    assert len(params["code_challenge"]) >= 43
    assert params["state"] and params["nonce"] and params["state"] != params["nonce"]
    assert params["prompt"] == "login"
    # The deployment's public address (PUBLIC_URL), whichever host the browser used.
    assert params["redirect_uri"] == "https://testserver" + reverse("account-sso-callback")
    assert "openid" in params["scope"].split()
    # Nothing secret leaves for the browser: not the verifier, not the client secret.
    pending = client.session[sso.PENDING_KEY]
    assert pending["code_verifier"] not in location
    assert CLIENT_SECRET not in location


def test_a_linked_staff_account_signs_in_and_follows_the_session_rules(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    response = sign_in(client, "/clients/")
    assert response.status_code == 302
    assert response["Location"] == "/clients/"
    assert signed_in_as(client) == str(staff.pk)
    session = AccountSession.objects.get(user=staff)
    assert session.factor == SignInFactor.SINGLE_SIGN_ON
    assert session.ended_at is None
    event = SignInEvent.objects.get(user_id=staff.pk, kind=SignInEvent.Kind.SIGNED_IN)
    assert event.factor == SignInFactor.SINGLE_SIGN_ON
    assert event.session == session.pk
    link = SingleSignOnLink.objects.get(user=staff)
    assert link.last_used_at is not None
    (signed,) = audit(staff, sso.SIGNED_IN)
    assert signed.actor_id == staff.pk
    assert signed.after["link"] == link.pk
    assert signed.after["session"] == str(session.pk)
    # Nothing the person is at the provider goes into the audit history.
    payload = str(signed.before) + str(signed.after)
    assert SUBJECT not in payload and "pat.example" not in payload
    # The session is an ordinary one: listed on Where you are signed in.
    assert client.get(reverse("account-sessions")).status_code == 200


def test_the_answer_is_used_once(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    back = local(at_provider(start(client)))
    assert client.get(back).status_code == 302
    assert signed_in_as(client) == str(staff.pk)
    client.logout()
    replay = client.get(back)
    assert replay["Location"] == reverse("account_login")
    assert signed_in_as(client) is None


def test_an_answer_for_another_browser_or_a_changed_state_is_refused(client, provider, staff):
    from django.test import Client

    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    back = local(at_provider(start(client)))
    other = Client()
    assert other.get(back)["Location"] == reverse("account_login")
    assert signed_in_as(other) is None
    # The browser that started it, with the state changed: refused, and the request is used up.
    tampered = re.sub(r"state=[^&]+", "state=forged", back)
    assert client.get(tampered)["Location"] == reverse("account_login")
    assert signed_in_as(client) is None
    assert client.get(back)["Location"] == reverse("account_login")
    assert signed_in_as(client) is None


def test_an_unlinked_identity_is_refused_without_naming_any_account(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    provider.next_subject = "someone-else"
    response = sign_in(client)
    assert response["Location"] == reverse("account_login")
    assert signed_in_as(client) is None
    page = client.get(reverse("account_login")).content.decode()
    assert "Single sign-on did not sign you in." in page
    assert staff.username not in page.split('id="vr-help')[0]
    assert staff.email not in page
    assert not AccountSession.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="account.single_sign_on_").exists()


def test_the_same_message_for_a_deactivated_account_which_is_recorded(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    staff.is_active = False
    staff.save()
    response = sign_in(client)
    assert response["Location"] == reverse("account_login")
    assert signed_in_as(client) is None
    assert (
        "Single sign-on did not sign you in."
        in client.get(reverse("account_login")).content.decode()
    )
    refused = SignInEvent.objects.get(user_id=staff.pk, kind=SignInEvent.Kind.REFUSED)
    assert refused.factor == SignInFactor.SINGLE_SIGN_ON
    assert refused.ending == AccountSession.Ending.DEACTIVATED
    (event,) = audit(staff, sso.REFUSED_ACTION)
    assert event.after["refused"] == AccountSession.Ending.DEACTIVATED


def test_a_portal_account_never_signs_in_this_way_even_with_a_forged_link(
    client, provider, make_user
):
    from clients.models import Client as Organization

    portal = make_user("portal-pat", client=Organization.objects.create(name="Example Clinic"))
    # A link no page can make (raw rows bypass the service): refused all the same.
    SingleSignOnLink.objects.create(user=portal, issuer=provider.issuer, subject=SUBJECT)
    response = sign_in(client)
    assert response["Location"] == reverse("account_login")
    assert signed_in_as(client) is None
    refused = SignInEvent.objects.get(user_id=portal.pk, kind=SignInEvent.Kind.REFUSED)
    assert refused.ending == AccountSession.Ending.SINGLE_SIGN_ON_REFUSED


def test_the_accounts_second_factor_is_still_asked(client, provider, staff):
    secret = generate_totp_secret()
    TOTP.activate(staff, secret)
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    response = sign_in(client)
    assert response["Location"] == reverse("mfa_authenticate")
    assert signed_in_as(client) is None
    code = code_for(secret)
    done = client.post(reverse("mfa_authenticate"), {"code": code})
    assert done.status_code == 302
    assert signed_in_as(client) == str(staff.pk)
    session = AccountSession.objects.get(user=staff)
    assert session.factor == SignInFactor.SINGLE_SIGN_ON_AUTHENTICATOR


def test_the_provider_stands_for_the_second_factor_only_where_the_deployment_says_so(
    client, provider, staff, settings
):
    from core.models import SecondFactorRule

    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = True
    TOTP.activate(staff, generate_totp_secret())
    SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True})
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    response = sign_in(client)
    assert response.status_code == 302 and response["Location"] == "/"
    assert signed_in_as(client) == str(staff.pk)
    session = AccountSession.objects.get(user=staff)
    assert session.factor == SignInFactor.SINGLE_SIGN_ON_PROVIDER
    assert session.second_factor_required is False


def test_by_default_the_laboratorys_rule_holds_a_session_without_an_authenticator(
    client, provider, staff
):
    from core.models import SecondFactorRule

    SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True})
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    sign_in(client)
    assert signed_in_as(client) == str(staff.pk)
    assert AccountSession.objects.get(user=staff).second_factor_required is True
    assert client.get("/clients/")["Location"] == reverse("account-second-factor")


def test_a_next_page_on_another_site_is_ignored(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    for target in ("https://elsewhere.example/", "//elsewhere.example/", "/\\elsewhere.example"):
        client.logout()
        response = sign_in(client, target)
        assert response["Location"] == "/", target
        assert signed_in_as(client) == str(staff.pk)


# --- Linking -------------------------------------------------------------------------------------


def test_the_owner_links_their_account_after_confirming_it_is_them(client, provider, staff):
    password_sign_in(client, staff)
    response = link_account(client, staff, provider)
    assert response["Location"] == reverse("account-single-sign-on")
    link = SingleSignOnLink.objects.get(user=staff)
    assert (link.issuer, link.subject, link.label) == (provider.issuer, SUBJECT, "pat.example")
    (event,) = audit(staff, sso.LINKED)
    assert event.actor_id == staff.pk
    assert event.after["link"] == link.pk
    assert SUBJECT not in str(event.after) and "pat.example" not in str(event.after)
    # Linking always asks the provider to authenticate the person anew.
    assert provider.authorize_requests[-1]["prompt"] == "login"
    page = client.get(reverse("account-single-sign-on")).content.decode()
    assert "pat.example" in page and "Unlink" in page
    # And it signs in.
    client.logout()
    sign_in(client)
    assert signed_in_as(client) == str(staff.pk)
