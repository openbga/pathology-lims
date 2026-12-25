"""From a session that single sign-on started (accounts.middleware), the pages that change the
account's sign-in factors need a fresh local proof (the password or an authenticator code given on
the re-authentication page); an account with neither cannot change them from that session. And the
provider's answer is taken once, also when two requests carry it at the same moment."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connections
from django.test import Client as BrowserClient
from django.urls import reverse

from accounts import single_sign_on as sso
from accounts.compromised import NOT_YET, drawn_password, is_marked, mark_compromised
from accounts.middleware import FACTOR_ROUTES, MARKED_PASSWORD, NO_LOCAL_PROOF
from accounts.models import AccountSession, SingleSignOnLink
from core.models import SecondFactorRule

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


def test_a_provider_session_adds_no_address_for_a_password_reset_without_the_local_proof(
    client, linked
):
    """A password reset is sent to the account's addresses: adding one would set a password."""
    sso_session(client, linked)
    add = {"action_add": "1", "email": "someone-else@example.invalid"}
    response = client.post(reverse("account_email"), add)
    assert response["Location"].startswith(reverse("account_reauthenticate"))
    assert not EmailAddress.objects.filter(email=add["email"]).exists()
    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    client.post(reverse("account_email"), add)
    assert EmailAddress.objects.filter(user=linked, email=add["email"]).exists()


TYPED = "typed-synthetic-passphrase-not-kept"


def kept_in_session(browser):
    return json.dumps(dict(browser.session.items()), default=str)


def test_a_form_sent_without_the_local_proof_is_not_kept(client, linked):
    sso_session(client, linked)
    typed = {"password1": TYPED, "password2": TYPED}
    response = client.post(reverse("account_set_password"), typed)
    assert response["Location"].startswith(reverse("account_reauthenticate") + "?next=")
    assert NOT_YET in [str(m) for m in get_messages(response.wsgi_request)]
    assert TYPED not in kept_in_session(client)


def test_a_new_password_typed_after_the_proof_lapsed_is_not_kept(client, linked, make_user):
    TOTP.activate(linked, secret := generate_totp_secret())
    mark(make_user, linked)
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    typed = {"new_password1": TYPED, "new_password2": TYPED, "mark": "1"}
    response = client.post(reverse("account-new-password"), typed)
    assert response["Location"].startswith(reverse("mfa_reauthenticate") + "?next=")
    assert TYPED not in kept_in_session(client)
    assert is_marked(linked.pk)


def test_the_local_proof_does_not_open_email_addresses_while_a_factor_is_required(client, linked):
    """The proof returns the browser to the page as a new request, which the hold refuses."""
    SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True, "revision": 1})
    sso_session(client, linked)
    add = {"action_add": "1", "email": "someone-else@example.invalid"}
    asked = client.post(reverse("account_email"), add)
    proof = client.post(asked["Location"], {"password": PASSWORD})
    assert proof["Location"] == reverse("account_email")
    for held in (client.get(proof["Location"]), client.post(proof["Location"], add)):
        assert held["Location"] == reverse("account-second-factor")
    assert not EmailAddress.objects.filter(email=add["email"]).exists()


def test_the_local_proof_does_not_open_email_addresses_while_the_password_is_marked(
    client, linked, make_user
):
    TOTP.activate(linked, secret := generate_totp_secret())
    mark(make_user, linked)
    sign_in(client)
    client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    add = {"action_add": "1", "email": "someone-else@example.invalid"}
    asked = client.post(reverse("account_email"), add)
    assert asked["Location"].startswith(reverse("mfa_reauthenticate") + "?next=")
    cache.clear()  # the same code again: only the holds are tested here
    proof = client.post(asked["Location"], {"code": code_for(secret)})
    assert proof["Location"] == reverse("account_email")
    for held in (client.get(proof["Location"]), client.post(proof["Location"], add)):
        assert held["Location"] == reverse("account-new-password")
    assert not EmailAddress.objects.filter(email=add["email"]).exists()


def mark(make_user, account):
    owner = make_user("mark-owner", "admin", is_staff=True, is_superuser=True)
    mark_compromised(
        actor=owner, account_id=account.pk, reason="Synthetic mark", drawn=drawn_password(account)
    )


def test_a_marked_password_is_no_proof_on_the_way_to_a_second_factor(client, linked, make_user):
    """The second-factor rule holds the session before Choose a new password does: from there the
    marked password must not add the app whose code would then choose the new password."""
    mark(make_user, linked)
    SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True, "revision": 1})
    sso_session(client, linked)
    assert client.get("/")["Location"] == reverse("account-second-factor")
    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    for page in ("mfa_activate_totp", "mfa_view_recovery_codes"):
        response = client.get(reverse(page))
        assert response["Location"] == reverse("dashboard"), page
        assert MARKED_PASSWORD in [str(m) for m in get_messages(response.wsgi_request)]
    assert is_marked(linked.pk)
    assert not Authenticator.objects.filter(user=linked).exists()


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
