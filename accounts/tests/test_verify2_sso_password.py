"""Independent verification of recovery after a marked password in a staff SSO session."""

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.core.cache import cache
from django.test import Client as BrowserClient
from django.urls import reverse

from accounts.compromised import CHANGED_ACTION, open_mark
from accounts.models import AccountSession, SignInFactor, SingleSignOnLink
from core.models import AuditEvent

from .conftest import PASSWORD, SSO_SUBJECT
from .test_compromised_password import NEW_PASSWORD, mark_url
from .test_confirm_identity import code_for
from .test_single_sign_on import password_sign_in, sign_in, signed_in_as

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]


@pytest.fixture(autouse=True)
def clear_sign_in_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def linked_staff(provider, staff, settings):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SSO_SUBJECT)
    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = True
    return staff


@pytest.fixture
def mark_password(make_user):
    admin = make_user("sso-recovery-owner", is_staff=True, is_superuser=True)
    browser = BrowserClient()
    password_sign_in(browser, admin)

    def mark(staff):
        route = mark_url(staff)
        confirmation = browser.get(route).context["form"]
        marked = browser.post(
            route,
            {
                "drawn": confirmation["drawn"].value(),
                "confirm_password": PASSWORD,
                "reason": "Password reported compromised.",
            },
        )
        assert marked.url == reverse("admin:accounts_user_change", args=[staff.pk])
        return open_mark(staff.pk)

    return mark


def start_recovery(client, staff):
    destination = reverse("account-sessions")
    recovery = reverse("account-new-password")
    assert sign_in(client, destination).url == destination
    assert signed_in_as(client) == str(staff.pk)
    assert AccountSession.objects.get(user=staff).factor == SignInFactor.SINGLE_SIGN_ON_PROVIDER
    assert client.get(destination).url == recovery
    return recovery, destination


def test_marked_provider_session_without_an_app_offers_no_password_change(
    client, linked_staff, mark_password, monkeypatch
):
    from unittest.mock import Mock

    mark = mark_password(linked_staff)
    stored = linked_staff.password
    recovery, _ = start_recovery(client, linked_staff)
    writer = Mock(
        side_effect=AssertionError("An owner without the app must not reach the password writer")
    )
    monkeypatch.setattr("accounts.compromised.choose_new_password", writer)
    completed_form = {"mark": mark.pk, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
    for page in (client.get(recovery), client.post(recovery, completed_form)):
        assert page.status_code == 200
        assert page.context["form"] is None
        assert b"reset your password" in page.content
    writer.assert_not_called()
    linked_staff.refresh_from_db()
    mark.refresh_from_db()
    assert linked_staff.password == stored
    assert mark.lifted_at is None
    assert not AuditEvent.objects.filter(
        action=CHANGED_ACTION, object_type="accounts.user", object_id=str(linked_staff.pk)
    ).exists()


def test_marked_provider_session_can_replace_password_after_fresh_app_code(
    client, linked_staff, mark_password
):
    secret = generate_totp_secret()
    TOTP.activate(linked_staff, secret)
    mark = mark_password(linked_staff)
    recovery, destination = start_recovery(client, linked_staff)
    session = AccountSession.objects.get(user=linked_staff)

    prompt = client.get(recovery)
    assert prompt.url.startswith(reverse("mfa_reauthenticate") + "?next=")
    proof = client.post(prompt.url, {"code": code_for(secret)})
    assert proof.url == recovery
    form = client.get(recovery).context["form"]
    assert form["mark"].value() == mark.pk
    saved = client.post(
        recovery,
        {
            "mark": form["mark"].value(),
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        },
    )
    assert saved.url == destination
    assert client.get(destination).status_code == 200
    mark.refresh_from_db()
    session.refresh_from_db()
    linked_staff.refresh_from_db()
    assert mark.lifted_at is not None
    assert session.ended_at is None and signed_in_as(client) == str(linked_staff.pk)
    assert linked_staff.check_password(NEW_PASSWORD)
    event = AuditEvent.objects.get(
        action=CHANGED_ACTION, object_type="accounts.user", object_id=str(linked_staff.pk)
    )
    assert event.actor_id == linked_staff.pk and event.after == {"compromised_mark": mark.pk}


def test_marked_password_requires_fresh_app_or_recovery_proof(
    linked_staff, mark_password, monkeypatch
):
    # Ruled (Q5): fresh recovery-code proof is accepted even when the password is marked.
    import time
    from unittest.mock import sentinel

    from allauth.account.internal.flows import login
    from allauth.mfa.models import Authenticator
    from django.test import RequestFactory

    from accounts import compromised
    from accounts.compromised import NO_AUTHENTICATOR, provider_session_proof

    mark_password(linked_staff)
    request = RequestFactory().get(reverse("account-new-password"))
    request.user = linked_staff
    record = {"method": "password", "reauthenticated": True, "at": time.time()}
    monkeypatch.setattr(login, "get_authentication_records", lambda *_: [record])
    monkeypatch.setattr(compromised, "ask_for_proof", lambda *_: sentinel.prompt)

    assert provider_session_proof(request, linked_staff) == (None, NO_AUTHENTICATOR)
    TOTP.activate(linked_staff, generate_totp_secret())
    RecoveryCodes.activate(linked_staff)
    assert provider_session_proof(request, linked_staff) == (sentinel.prompt, None)

    codes = Authenticator.objects.get(user=linked_staff, type=Authenticator.Type.RECOVERY_CODES)
    record.update(method="mfa", id=codes.pk)
    assert provider_session_proof(request, linked_staff) == (None, None)
