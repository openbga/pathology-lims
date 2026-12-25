"""From a session that single sign-on started (accounts.middleware), the pages that change the
account's sign-in factors need a fresh local proof (the password or an authenticator code given on
the re-authentication page); an account with neither cannot change them from that session. And the
provider's answer is taken once, also when two requests carry it at the same moment."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connections
from django.test import Client as BrowserClient
from django.urls import reverse

from accounts import single_sign_on as sso
from accounts.middleware import FACTOR_ROUTES, NO_LOCAL_PROOF
from accounts.models import AccountSession, SingleSignOnLink

from .conftest import PASSWORD
from .test_confirm_identity import code_for
from .test_single_sign_on import (
    SUBJECT,
    at_provider,
    local,
    password_sign_in,
    sign_in,
    signed_in_as,
    start,
)

pytestmark = pytest.mark.django_db

WAIT = 15
# Each page of FACTOR_ROUTES, as a person opens it.
PAGES = sorted(FACTOR_ROUTES)


@pytest.fixture(autouse=True)
def fresh_limits(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def linked(provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    return staff


def sso_session(browser, user):
    assert sign_in(browser)["Location"] == "/"
    assert signed_in_as(browser) == str(user.pk)
    return AccountSession.objects.get(user=user, ended_at__isnull=True)


@pytest.mark.parametrize("page", PAGES)
def test_a_provider_session_proves_the_password_again_before_changing_factors(client, linked, page):
    sso_session(client, linked)
    response = client.get(reverse(page))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_reauthenticate") + "?next=")
    # After the password is given again, the page opens (or allauth sends it on as it always does).
    proof = client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    assert proof.status_code == 302
    again = client.get(reverse(page))
    assert not (again.status_code == 302 and "reauthenticate" in again["Location"])


@pytest.mark.parametrize("page", PAGES)
def test_a_provider_session_of_an_account_with_an_app_proves_a_code_again(client, linked, page):
    secret = generate_totp_secret()
    TOTP.activate(linked, secret)
    linked.set_unusable_password()
    linked.save(update_fields=["password"])
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    assert signed_in_as(client) == str(linked.pk)
    response = client.get(reverse(page))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_reauthenticate") + "?next=")


@pytest.mark.parametrize("page", PAGES)
def test_a_provider_session_of_an_account_with_no_local_factor_cannot_change_them(
    client, linked, page
):
    linked.set_unusable_password()
    linked.save(update_fields=["password"])
    sso_session(client, linked)
    response = client.get(reverse(page))
    assert response["Location"] == reverse("dashboard")
    assert NO_LOCAL_PROOF in [str(m) for m in get_messages(response.wsgi_request)]
    assert not Authenticator.objects.filter(user=linked).exists()
    linked.refresh_from_db()
    assert not linked.has_usable_password()


def test_setting_a_password_from_a_provider_session_needs_the_local_proof(client, linked):
    """The one page allauth asks no proof for (an account without a usable password)."""
    linked.set_unusable_password()
    linked.save(update_fields=["password"])
    sso_session(client, linked)
    response = client.post(
        reverse("account_set_password"),
        {"password1": "A-much-longer-synthetic-passphrase-1", "password2": "x"},
    )
    assert response["Location"] == reverse("dashboard")
    linked.refresh_from_db()
    assert not linked.has_usable_password()


def test_changing_the_password_from_a_provider_session_asks_for_the_current_one(client, linked):
    sso_session(client, linked)
    page = client.get(reverse("account_change_password"))
    assert page.status_code == 200
    assert "oldpassword" in page.context["form"].fields


@pytest.mark.confirmation
def test_linking_from_a_provider_session_asks_for_the_password(client, linked):
    sso_session(client, linked)
    sso.unlink_own(actor=linked, drawn=SingleSignOnLink.objects.get(user=linked).pk)
    response = client.post(reverse("account-single-sign-on"))
    assert response.status_code == 200
    assert "confirm_password" in response.context["form"].fields
    assert sso.PENDING_KEY not in client.session


@pytest.mark.confirmation
def test_linking_from_a_provider_session_of_an_account_with_no_local_factor_is_refused(
    client, linked
):
    linked.set_unusable_password()
    linked.save(update_fields=["password"])
    sso_session(client, linked)
    sso.unlink_own(actor=linked, drawn=SingleSignOnLink.objects.get(user=linked).pk)
    response = client.post(reverse("account-single-sign-on"))
    assert response.status_code == 200
    assert sso.PENDING_KEY not in client.session
    assert not SingleSignOnLink.objects.filter(user=linked, unlinked_at__isnull=True).exists()


def test_a_password_session_is_not_held_to_the_extra_proof(client, staff, provider):
    password_sign_in(client, staff)
    response = client.get(reverse("account_set_password"))
    # allauth sends an account with a password on to Change password, as before.
    assert response["Location"] == reverse("account_change_password")


# --- The provider's answer is taken once ----------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_requests_carrying_one_answer_at_the_same_moment_go_on_once(
    provider, linked, monkeypatch
):
    # The provider here would honour its code twice: only the application's claim stops the second.
    provider.reuse_codes = True
    browser = BrowserClient()
    back = local(at_provider(start(browser)))
    # Both requests read the browser's session (and its request) before either answers.
    both_read = threading.Barrier(2)
    real = sso.answered

    def answered(pending, params):
        result = real(pending, params)
        both_read.wait(WAIT)
        return result

    monkeypatch.setattr(sso, "answered", answered)
    cookies = browser.cookies

    def carry():
        other = BrowserClient()
        other.cookies = cookies
        try:
            response = other.get(back)
            return response.status_code, response.get("Location")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(carry) for _ in range(2)]
        outcomes = [future.result(WAIT * 2) for future in results]
    went_on = [outcome for outcome in outcomes if outcome[1] == "/"]
    refused = [outcome for outcome in outcomes if outcome[1] == reverse("account_login")]
    assert len(went_on) == 1, outcomes
    assert len(refused) == 1, outcomes
    assert AccountSession.objects.filter(user=linked).count() == 1
