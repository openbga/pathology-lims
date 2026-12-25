"""Independent checks of fresh local confirmation in staff SSO sessions."""

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client as BrowserClient
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.compromised import open_mark
from accounts.middleware import NO_LOCAL_PROOF
from accounts.models import AccountSession, SignInFactor, SingleSignOnLink

from .conftest import PASSWORD, SSO_SUBJECT
from .test_compromised_password import NEW_PASSWORD, mark_url
from .test_confirm_identity import code_for
from .test_single_sign_on import password_sign_in, sign_in, signed_in_as

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def linked_staff(provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SSO_SUBJECT)
    return staff


def test_local_password_confirmation_opens_authenticator_setup(client, linked_staff):
    assert sign_in(client).url == reverse("dashboard")
    assert signed_in_as(client) == str(linked_staff.pk)
    route = reverse("mfa_activate_totp")
    response = client.get(route)
    assert response.url.startswith(reverse("account_reauthenticate") + "?next=")
    confirmation = client.post(response.url, {"password": PASSWORD})
    assert confirmation.url == route
    assert client.get(route).status_code == 200


def test_provider_factor_does_not_replace_local_proof_for_a_password_setup(
    client, linked_staff, settings
):
    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = True
    linked_staff.set_unusable_password()
    linked_staff.save(update_fields=["password"])
    secret = generate_totp_secret()
    TOTP.activate(linked_staff, secret)

    assert sign_in(client).url == reverse("dashboard")
    assert signed_in_as(client) == str(linked_staff.pk)
    assert (
        AccountSession.objects.get(user=linked_staff).factor == SignInFactor.SINGLE_SIGN_ON_PROVIDER
    )
    route = reverse("account_set_password")
    response = client.get(route)
    assert response.url.startswith(reverse("mfa_reauthenticate") + "?next=")
    confirmation = client.post(response.url, {"code": code_for(secret)})
    assert confirmation.url == route
    assert client.get(route).status_code == 200
    saved = client.post(route, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD})
    assert saved.status_code == 302
    linked_staff.refresh_from_db()
    assert linked_staff.check_password(NEW_PASSWORD)


def test_provider_factor_without_a_local_credential_directs_owner_to_administrator(
    client, linked_staff, settings
):
    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = True
    linked_staff.set_unusable_password()
    linked_staff.save(update_fields=["password"])

    assert sign_in(client).url == reverse("dashboard")
    assert signed_in_as(client) == str(linked_staff.pk)
    response = client.get(reverse("account_set_password"))
    assert response.url == reverse("dashboard")
    assert NO_LOCAL_PROOF in [str(message) for message in get_messages(response.wsgi_request)]
    linked_staff.refresh_from_db()
    assert not linked_staff.has_usable_password()


def shows_reset_guidance(response):
    main = response.content.decode().partition("<main")[2].partition("</main>")[0]
    words = " ".join(strip_tags(main).casefold().split())
    return "administrator" in words and "reset your password" in words


@pytest.fixture
def administrator(make_user):
    user = make_user("sso-review-administrator", is_staff=True, is_superuser=True)
    browser = BrowserClient()
    password_sign_in(browser, user)
    return browser


@pytest.mark.confirmation
def test_marked_password_page_directs_sso_owner_to_administrator_without_local_proof(
    client, linked_staff, administrator
):
    marked_url = mark_url(linked_staff)
    drawn = administrator.get(marked_url).context["form"]["drawn"].value()
    account_page = reverse("admin:accounts_user_change", args=[linked_staff.pk])
    marked = administrator.post(
        marked_url,
        {"drawn": drawn, "reason": "Password reported compromised.", "confirm_password": PASSWORD},
    )
    assert marked.url == account_page
    disabled = administrator.post(
        reverse("admin:auth_user_password_change", args=[linked_staff.pk]),
        {"usable_password": "false", "unset-password": "1", "confirm_password": PASSWORD},
    )
    assert disabled.url == account_page
    linked_staff.refresh_from_db()
    assert not linked_staff.has_usable_password()
    assert open_mark(linked_staff.pk) is not None

    sign_in(client)
    assert signed_in_as(client) == str(linked_staff.pk)
    assert AccountSession.objects.get(user=linked_staff).factor == SignInFactor.SINGLE_SIGN_ON
    # Read the page only. The owner should see recovery guidance instead of a replacement form.
    page = client.get(reverse("account-new-password"), follow=True)
    assert page.status_code == 200
    # The page help names the button too, so the form itself is what must be missing.
    main = page.content.decode().split('id="vr-documentation"')[0]
    assert 'name="new_password1"' not in main
    assert shows_reset_guidance(page)


@pytest.mark.confirmation
def test_linking_page_directs_sso_owner_to_administrator_without_local_proof(
    client, linked_staff, administrator
):
    linked_staff.set_unusable_password()
    linked_staff.save(update_fields=["password"])
    assert sign_in(client).url == reverse("dashboard")
    assert signed_in_as(client) == str(linked_staff.pk)

    unlink = reverse("admin:accounts_user_single_sign_on", args=[linked_staff.pk])
    drawn = administrator.get(unlink).context["form"]["drawn"].value()
    unlinked = administrator.post(
        unlink,
        {"drawn": drawn, "reason": "Identity retired.", "confirm_password": PASSWORD},
    )
    assert unlinked.url == reverse("admin:accounts_user_change", args=[linked_staff.pk])
    assert SingleSignOnLink.objects.get(user=linked_staff).unlinked_at is not None

    owner_page = reverse("account-single-sign-on")
    page = client.get(owner_page, follow=True)
    assert page.status_code == 200
    if not shows_reset_guidance(page):
        # Follow the ordinary Link action as this owner. There is no factor to enter.
        page = client.post(owner_page, {}, follow=True)
    assert not SingleSignOnLink.objects.filter(user=linked_staff, unlinked_at__isnull=True).exists()
    assert shows_reset_guidance(page), page.context["form"].non_field_errors().as_text()


@pytest.mark.django_db(transaction=True)
def test_idle_warning_with_committed_browser_requests(client, linked_staff):
    from django.db import connection

    from .test_review_sso_session_rules import (
        test_sso_idle_status_warns_without_activity_and_continue_extends_it as check_idle,
    )

    assert connection.get_autocommit()
    check_idle(client, linked_staff)
