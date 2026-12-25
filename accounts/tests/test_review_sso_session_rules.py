"""Staff sessions started through the laboratory's in-process test provider."""

from datetime import timedelta
from html import unescape

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.core.cache import cache
from django.db.models.functions import Now
from django.test import Client as BrowserClient
from django.urls import reverse

from accounts import sessions
from accounts.models import (
    AccountSession,
    CompromisedPassword,
    SignInEvent,
    SignInFactor,
    SingleSignOnLink,
)
from core.models import SecondFactorRule, SessionLimit

from .conftest import PASSWORD, SSO_SUBJECT
from .test_compromised_password import NEW_PASSWORD, mark
from .test_confirm_identity import code_for, wrong_code
from .test_single_sign_on import password_sign_in, sign_in, signed_in_as

pytestmark = pytest.mark.django_db

Kind = SignInEvent.Kind
Ending = AccountSession.Ending


@pytest.fixture(autouse=True)
def fresh_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def linked_staff(provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SSO_SUBJECT)
    return staff


def session_for(browser, staff):
    assert signed_in_as(browser) == str(staff.pk)
    return AccountSession.objects.get(user=staff, pk=browser.session[sessions.SESSION_KEY])


def sign_out_entry(row, ending):
    row.refresh_from_db()
    event = SignInEvent.objects.get(user=row.user, session=row.pk, kind=Kind.SIGNED_OUT)
    assert row.ending == event.ending == ending
    assert row.ended_at == event.occurred_at


@pytest.mark.parametrize(
    "require_app,provider_factor,local_factor,expected_factor",
    [
        pytest.param(False, False, None, SignInFactor.SINGLE_SIGN_ON, id="sso-alone"),
        pytest.param(True, False, None, SignInFactor.SINGLE_SIGN_ON, id="enrolment-required"),
        pytest.param(
            False, False, "totp", SignInFactor.SINGLE_SIGN_ON_AUTHENTICATOR, id="enrolled-app"
        ),
        pytest.param(
            True, False, "recovery", SignInFactor.SINGLE_SIGN_ON_RECOVERY_CODE, id="recovery-code"
        ),
        pytest.param(
            True, True, None, SignInFactor.SINGLE_SIGN_ON_PROVIDER, id="provider-factor-no-app"
        ),
        pytest.param(
            True, True, "totp", SignInFactor.SINGLE_SIGN_ON_PROVIDER, id="provider-factor-with-app"
        ),
    ],
)
def test_sso_session_and_history_record_sign_in_factors(
    client, linked_staff, settings, require_app, provider_factor, local_factor, expected_factor
):
    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = provider_factor
    if require_app:
        SecondFactorRule.objects.update_or_create(pk=1, defaults={"staff": True})
    if local_factor:
        secret = generate_totp_secret()
        TOTP.activate(linked_staff, secret)
    if local_factor == "recovery":
        recovery_code = RecoveryCodes.activate(linked_staff).get_unused_codes()[0]

    dashboard = reverse("dashboard")
    response = sign_in(client, dashboard)
    if local_factor and not provider_factor:
        mfa = reverse("mfa_authenticate")
        assert response.url == mfa
        assert signed_in_as(client) is None
        assert not AccountSession.objects.filter(user=linked_staff).exists()
        code = recovery_code if local_factor == "recovery" else code_for(secret)
        response = client.post(mfa, {"code": code})
    assert response.url == dashboard
    row = session_for(client, linked_staff)
    assert row.ended_at is None
    assert row.factor == expected_factor
    assert row.second_factor_required == (require_app and not provider_factor)
    recorded = SignInEvent.objects.get(user=linked_staff, kind=Kind.SIGNED_IN)
    assert recorded.factor == expected_factor
    assert recorded.session == row.pk
    assert recorded.occurred_at == row.started_at

    if require_app and not (local_factor or provider_factor):
        enrolment = reverse("account-second-factor")
        assert client.get(dashboard).url == enrolment
        assert client.get(reverse("account-sessions")).url == enrolment
        assert client.get(enrolment).status_code == 200
    else:
        assert client.get(dashboard).status_code == 200
        history = client.get(reverse("account-sign-ins"))
        assert history.status_code == 200
        assert [entry.details for entry in history.context["entries"]] == [expected_factor.label]
        assert expected_factor.label in unescape(history.content.decode())


def test_sso_local_authenticator_failure_counts_toward_sign_in_limit(
    client, linked_staff, settings
):
    settings.ACCOUNT_RATE_LIMITS = {"login_failed": "1/m/key"}
    secret = generate_totp_secret()
    TOTP.activate(linked_staff, secret)
    mfa = reverse("mfa_authenticate")

    assert sign_in(client).url == mfa
    assert client.post(mfa, {"code": wrong_code(secret)}).status_code == 200
    assert client.post(mfa, {"code": code_for(secret)}).status_code == 200
    assert signed_in_as(client) is None
    assert not AccountSession.objects.filter(user=linked_staff).exists()
    assert list(
        SignInEvent.objects.filter(user=linked_staff).order_by("pk").values_list("kind", "factor")
    ) == [(Kind.FAILED, SignInFactor.SECOND_FACTOR), (Kind.LOCKED_OUT, SignInFactor.SECOND_FACTOR)]


# Ruled (verification): each request commits on its own, as in the application, so the status read
# by one request sees the activity another wrote with its own clock (the assertions are unchanged).
@pytest.mark.django_db(transaction=True)
def test_sso_idle_status_warns_without_activity_and_continue_extends_it(client, linked_staff):
    SessionLimit.objects.create(audience="staff", inactivity_minutes=5, maximum_hours=2)
    assert sign_in(client).url == reverse("dashboard")
    row = session_for(client, linked_staff)
    protected = reverse("account-sessions")
    assert client.get(protected).status_code == 200
    AccountSession.objects.filter(pk=row.pk).update(last_active_at=Now() - timedelta(minutes=4))
    row.refresh_from_db()
    before = row.last_active_at

    status = client.get(reverse("account-session")).json()
    assert status["signed_in"] is True
    assert status["warning_seconds"] == 120
    assert 0 < status["inactivity_seconds"] <= 60
    row.refresh_from_db()
    assert row.last_active_at == before

    continued = client.post(reverse("account-session-continue")).json()
    assert continued["signed_in"] is True
    assert continued["inactivity_limit_seconds"] == 300
    assert continued["warning_seconds"] < continued["inactivity_seconds"] <= 300
    row.refresh_from_db()
    assert row.last_active_at > before

    AccountSession.objects.filter(pk=row.pk).update(last_active_at=Now() - timedelta(minutes=6))
    assert client.get(protected).url.startswith(reverse("account_login"))
    sign_out_entry(row, Ending.INACTIVITY)
    assert row.ended_at == row.last_active_at + timedelta(minutes=5)


def test_sso_maximum_lifetime_filters_session_list_and_records_expiry(client, linked_staff):
    SessionLimit.objects.create(audience="staff", inactivity_minutes=15, maximum_hours=1)
    other = BrowserClient()
    list_route = reverse("account-sessions")
    assert sign_in(other).url == reverse("dashboard")
    assert sign_in(client).url == reverse("dashboard")
    old_row = session_for(other, linked_staff)
    current_row = session_for(client, linked_staff)

    listed = client.get(list_route).context
    assert listed["this_session"].id == str(current_row.pk)
    assert [row.id for row in listed["other_sessions"]] == [str(old_row.pk)]
    AccountSession.objects.filter(pk=old_row.pk).update(started_at=Now() - timedelta(minutes=56))
    status = other.get(reverse("account-session")).json()
    assert status["signed_in"] is True
    assert status["longest_warning_seconds"] == 300
    assert 0 < status["maximum_seconds"] <= 240
    continued = other.post(reverse("account-session-continue")).json()
    assert continued["signed_in"] is True
    assert 0 < continued["maximum_seconds"] <= status["maximum_seconds"]

    AccountSession.objects.filter(pk=old_row.pk).update(
        started_at=Now() - timedelta(minutes=61), last_active_at=Now()
    )
    listed = client.get(list_route).context
    assert listed["this_session"].id == str(current_row.pk)
    assert listed["other_sessions"] == []
    assert other.get(list_route).url.startswith(reverse("account_login"))
    sign_out_entry(old_row, Ending.MAXIMUM)
    assert old_row.ended_at == old_row.started_at + timedelta(hours=1)
    history = client.get(reverse("account-sign-ins"))
    assert Ending.MAXIMUM.label in history.content.decode()


def test_marking_password_ends_existing_sso_and_new_sso_can_replace_it(
    client, linked_staff, make_user
):
    owner = make_user("session-review-owner", is_superuser=True, is_staff=True)
    assert sign_in(client).url == reverse("dashboard")
    before = session_for(client, linked_staff)
    _, marked = mark(owner, linked_staff, reason="Laboratory requested a password replacement.")
    assert marked.url == reverse("admin:accounts_user_change", args=[linked_staff.pk])
    sign_out_entry(before, Ending.MARKED_COMPROMISED)
    assert client.get(reverse("dashboard")).url.startswith(reverse("account_login"))

    replacement = BrowserClient()
    next_page = reverse("account-sessions")
    # Ruled (Q5): the marked password cannot prove the account to a session the provider started,
    # so the account's authenticator does, given again before the new password is chosen. The
    # account gets an authenticator app, signs in through the provider with it, and gives a recovery
    # code on the re-authentication page.
    secret = generate_totp_secret()
    TOTP.activate(linked_staff, secret)
    recovery_code = RecoveryCodes.activate(linked_staff).get_unused_codes()[0]
    assert sign_in(replacement, next_page).url == reverse("mfa_authenticate")
    replacement.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    held = session_for(replacement, linked_staff)
    assert held.factor == SignInFactor.SINGLE_SIGN_ON_AUTHENTICATOR
    new_password = reverse("account-new-password")
    assert replacement.get(next_page).url == new_password
    asked = replacement.get(new_password)
    assert asked.url.startswith(reverse("mfa_reauthenticate") + "?next=")
    replacement.post(asked.url, {"code": recovery_code})
    page = replacement.get(new_password)
    saved = replacement.post(
        new_password,
        {
            "mark": page.context["form"]["mark"].value(),
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        },
    )
    assert saved.url == next_page
    assert replacement.get(next_page).status_code == 200
    assert session_for(replacement, linked_staff).pk == held.pk
    assert CompromisedPassword.objects.get(user=linked_staff).lifted_at is not None


def test_deactivation_ends_open_sso_sessions_and_records_later_refusal(
    client, linked_staff, make_user
):
    owner = make_user("session-review-owner", is_superuser=True, is_staff=True)
    administrator = BrowserClient()
    password_sign_in(administrator, owner)
    other = BrowserClient()
    assert sign_in(client).url == reverse("dashboard")
    assert sign_in(other).url == reverse("dashboard")
    rows = [session_for(browser, linked_staff) for browser in (client, other)]

    url = reverse("admin:accounts_user_deactivate", args=[linked_staff.pk])
    confirmation = administrator.get(url)
    response = administrator.post(
        url,
        {"drawn": confirmation.context["form"]["drawn"].value(), "reason": "Left the laboratory."},
    )
    assert response.url == reverse("admin:accounts_user_change", args=[linked_staff.pk])
    for browser, row in zip((client, other), rows, strict=True):
        sign_out_entry(row, Ending.DEACTIVATED)
        assert browser.get(reverse("dashboard")).url.startswith(reverse("account_login"))

    retry = BrowserClient()
    assert sign_in(retry).url == reverse("account_login")
    assert signed_in_as(retry) is None
    refusal = SignInEvent.objects.get(user=linked_staff, kind=Kind.REFUSED)
    assert (refusal.factor, refusal.ending) == (SignInFactor.SINGLE_SIGN_ON, Ending.DEACTIVATED)
    assert not AccountSession.objects.filter(user=linked_staff, ended_at__isnull=True).exists()


@pytest.mark.confirmation
def test_owner_unlink_keeps_open_sso_sessions_available(client, linked_staff):
    other = BrowserClient()
    assert sign_in(client).url == reverse("dashboard")
    assert sign_in(other).url == reverse("dashboard")
    current_row = session_for(client, linked_staff)
    other_row = session_for(other, linked_staff)

    unlink = reverse("account-single-sign-on")
    form = client.get(unlink).context["form"]
    assert "confirm_password" in form.fields
    response = client.post(unlink, {"drawn": form["drawn"].value(), "confirm_password": PASSWORD})
    assert response.url == unlink
    assert SingleSignOnLink.objects.get(user=linked_staff).unlinked_at is not None
    dashboard = reverse("dashboard")
    assert client.get(dashboard).status_code == 200
    assert other.get(dashboard).status_code == 200
    page = client.get(reverse("account-sessions"))
    assert page.context["this_session"].id == str(current_row.pk)
    assert [row.id for row in page.context["other_sessions"]] == [str(other_row.pk)]
    assert not SignInEvent.objects.filter(user=linked_staff, kind=Kind.SIGNED_OUT).exists()
