"""Independent staff SSO review. Use the real confirmation policy and synthetic identities."""

from datetime import timedelta

import pytest
from allauth.account.internal import stagekit
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models.functions import Now
from django.urls import reverse
from django.utils.html import escape

from accounts import single_sign_on as sso
from accounts.models import AccountSession, SignInEvent, SingleSignOnLink, User
from clients.models import Client as Organization
from clients.models import PortalAccess
from core.models import AuditEvent
from jobs.actor import system_account

from .conftest import PASSWORD, SSO_SUBJECT
from .test_confirm_identity import code_for
from .test_single_sign_on import at_provider, local, password_sign_in, sign_in

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]
OWNER_PAGE = "account-single-sign-on"


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


def answer_link(browser, response):
    assert response.status_code == 302
    page = browser.get(response["Location"])
    return browser.get(local(at_provider(page.context["continue_url"])))


def old_link(staff, provider):
    return SingleSignOnLink.objects.create(
        user=staff, issuer=provider.issuer, subject=SSO_SUBJECT, label="Synthetic owner"
    )


def link_events(action):
    return AuditEvent.objects.filter(action=action)


def test_owner_proves_both_local_factors_before_starting_link(client, staff, provider):
    client.force_login(staff)
    secret = generate_totp_secret()
    TOTP.activate(staff, secret)
    page = reverse(OWNER_PAGE)
    for form in ({}, {"confirm_password": PASSWORD}):
        assert client.post(page, form).status_code == 200
        assert sso.PENDING_KEY not in client.session
        assert provider.discovery_requests == 0
        assert not SingleSignOnLink.objects.exists()
    answer_link(
        client, client.post(page, {"confirm_password": PASSWORD, "confirm_code": code_for(secret)})
    )
    link = SingleSignOnLink.objects.get()
    assert link.user == staff and link.subject == SSO_SUBJECT
    assert link_events(sso.LINKED).get().actor_id == staff.pk


def test_link_and_sign_in_preserve_both_accounts_and_their_grants(
    client, staff, provider, make_user, capability
):
    other = make_user("cedar-office", "billing")
    staff.user_permissions.add(capability)
    provider.claims[SSO_SUBJECT] = {
        "email": other.email,
        "email_verified": True,
        "roles": ["admin"],
        "groups": ["billing"],
        "is_superuser": True,
    }

    def access():
        return [
            (
                user.pk,
                user.email,
                user.is_staff,
                user.is_superuser,
                list(user.groups.order_by("pk").values_list("pk", flat=True)),
                list(user.user_permissions.order_by("pk").values_list("pk", flat=True)),
            )
            for user in User.objects.order_by("pk")
        ]

    before = access()
    # An email match alone gives the provider no existing account.
    assert sign_in(client)["Location"] == reverse("account_login")
    assert "_auth_user_id" not in client.session
    assert not SingleSignOnLink.objects.exists()
    password_sign_in(client, staff)
    response = client.post(reverse(OWNER_PAGE), {"confirm_password": PASSWORD, "user_id": other.pk})
    answer_link(client, response)
    link = SingleSignOnLink.objects.get()
    assert (link.user_id, link.subject, link.label) == (staff.pk, SSO_SUBJECT, other.email)
    client.logout()
    assert sign_in(client)["Location"] == "/"
    assert client.session["_auth_user_id"] == str(staff.pk)
    assert access() == before


@pytest.mark.parametrize(
    "kind", ["unlinked", "ended", "inactive", "portal", "expired-portal", "jobs"]
)
def test_refusals_share_one_response_and_leave_no_login_stage(client, provider, staff, kind):
    from django.utils.timezone import now

    user = staff
    if kind in {"portal", "expired-portal"}:
        organization = Organization.objects.create(name="Example North Clinic")
        user = User.objects.create_user("north-portal", client=organization)
        if kind == "expired-portal":
            PortalAccess.objects.update_or_create(
                user=user, defaults={"client": organization, "ends_at": now() - timedelta(days=1)}
            )
    elif kind == "jobs":
        user = system_account()
        user.is_active = True
        user.save(update_fields=["is_active"])
    if kind != "unlinked":
        link = old_link(user, provider)
        if kind == "ended":
            sso.unlink_own(actor=user, drawn=link.pk)
        elif kind == "inactive":
            user.is_active = False
            user.save(update_fields=["is_active"])
    result = sign_in(client)
    assert (result.status_code, result["Location"]) == (302, reverse("account_login"))
    assert [str(m) for m in get_messages(result.wsgi_request)] == [sso.NOT_SIGNED_IN]
    assert {
        sso.PENDING_KEY,
        "_auth_user_id",
        stagekit.LOGIN_SESSION_KEY,
        AUTHENTICATION_METHODS_SESSION_KEY,
    }.isdisjoint(client.session.keys())
    assert not AccountSession.objects.exists()
    linked = kind not in {"unlinked", "ended"}
    assert link_events(sso.REFUSED_ACTION).filter(object_id=str(user.pk)).count() == int(linked)
    assert SignInEvent.objects.filter(
        user_id=user.pk, kind=SignInEvent.Kind.REFUSED
    ).count() == int(linked)


def test_shared_accounts_are_ineligible_at_the_sign_in_decision(staff):
    # The demo seed can mark a previously ordinary account shared when publishing its credentials.
    staff.credentials_locked = True
    staff.save(update_fields=["credentials_locked"])
    assert sso.link_refusal(staff) == sso.SHARED
    assert not sso.is_staff_account(staff)


@pytest.mark.parametrize("administrator", [True, False], ids=["administrator", "owner"])
def test_unlink_confirmation_is_checked_for_the_person_acting(
    client, staff, provider, make_user, administrator
):
    link = old_link(staff, provider)
    actor = make_user("cedar-admin", is_staff=True, is_superuser=True) if administrator else staff
    password_sign_in(client, actor)
    page = (
        reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
        if administrator
        else reverse(OWNER_PAGE)
    )
    reason = "Synthetic review of a retired provider identity."
    fields = {"drawn": link.pk, **({"reason": reason} if administrator else {})}
    missing = client.post(page, fields)
    assert missing.status_code == 200
    link.refresh_from_db()
    assert link.unlinked_at is None and not link_events(sso.UNLINKED).exists()
    if administrator:
        assert reason in missing.content.decode()
        assert (
            client.post(page, {"drawn": link.pk, "confirm_password": PASSWORD}).status_code == 200
        )
        link.refresh_from_db()
        assert link.unlinked_at is None
    success = client.post(page, {**fields, "confirm_password": PASSWORD})
    assert success.status_code == 302
    link.refresh_from_db()
    assert link.unlinked_at is not None
    event = link_events(sso.UNLINKED).get()
    assert event.actor_id == actor.pk and event.object_id == str(staff.pk)
    if administrator:
        assert event.reason == reason


@pytest.mark.parametrize("flags", [{"is_superuser": True}, {"is_staff": True}, {}])
def test_account_admin_unlink_needs_both_admin_flags(client, staff, make_user, provider, flags):
    link = old_link(staff, provider)
    actor = make_user("cedar-colleague", "histotechnologist", **flags)
    password_sign_in(client, actor)
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    response = client.post(
        url, {"drawn": link.pk, "reason": "Example reason.", "confirm_password": PASSWORD}
    )
    assert response.status_code in (302, 403)
    link.refresh_from_db()
    assert link.unlinked_at is None
    assert not link_events(sso.UNLINKED).exists()


def test_stale_owner_unlink_cannot_become_a_request_to_link(client, staff, provider, make_user):
    link = old_link(staff, provider)
    owner = reverse(OWNER_PAGE)
    password_sign_in(client, staff)
    assert client.get(owner).context["form"]["drawn"].value() == link.pk
    admin = make_user("cedar-manager", is_superuser=True, is_staff=True)
    sso.unlink_by_administrator(
        actor=admin, drawn=link.pk, account_id=staff.pk, reason="Retired identity."
    )
    response = client.post(owner, {"drawn": link.pk, "confirm_password": PASSWORD})
    assert (
        response.status_code,
        sso.PENDING_KEY in client.session,
        provider.discovery_requests,
    ) == (200, False, 0)
    assert (
        sso.CHANGED_MEANWHILE in response.content.decode()
        or sso.NOT_LINKED in response.content.decode()
    )


def test_admin_sees_the_typed_reason_if_owner_unlinks_while_form_is_open(
    client, provider, staff, make_user
):
    link = old_link(staff, provider)
    root = make_user("cedar-manager", is_superuser=True, is_staff=True)
    password_sign_in(client, root)
    page = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert client.get(page).context["link"] == link
    sso.unlink_own(actor=staff, drawn=link.pk)
    reason = "The laboratory has retired this identity."
    refused = client.post(page, {"drawn": link.pk, "reason": reason, "confirm_password": PASSWORD})
    assert refused.status_code == 200 and sso.NOT_LINKED in refused.content.decode()
    assert link_events(sso.UNLINKED).count() == 1
    assert reason in refused.content.decode()


def test_provider_label_is_escaped_and_error_text_is_not_displayed(client, staff, provider):
    label = "Cedar <North> & Pine"
    provider.claims[SSO_SUBJECT] = {"name": label}
    password_sign_in(client, staff)
    reply = answer_link(client, client.post(reverse(OWNER_PAGE), {"confirm_password": PASSWORD}))
    rendered = client.get(reply["Location"]).content.decode()
    assert str(escape(label)) in rendered and label not in rendered
    client.logout()
    provider.error = "Cedar <provider detail>"
    page = client.get(sign_in(client)["Location"]).content.decode()
    assert "The answer from Example Identity was not accepted" in page
    assert provider.error not in page and str(escape(provider.error)) not in page


def test_queryset_cannot_change_the_identity_or_reopen_the_link(staff, provider):
    link = old_link(staff, provider)
    rows = SingleSignOnLink.objects.filter(pk=link.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(subject="replacement-identity")
    # Ruled (SSO-15): the end is written with the database's clock, as the start is.
    rows.update(unlinked_at=Now())
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(unlinked_at=None)
    link.refresh_from_db()
    assert link.subject == SSO_SUBJECT and link.unlinked_at is not None


def test_inactive_and_scheduled_accounts_cannot_start_a_link(provider, staff):
    from uuid import uuid4

    from django.core.exceptions import PermissionDenied

    staff.is_active = False
    staff.save(update_fields=["is_active"])
    job_user = system_account()
    job_user.is_active = True
    job_user.save(update_fields=["is_active"])
    for user in (staff, job_user):
        with pytest.raises(PermissionDenied):
            sso.start_link(actor=user, session_id=uuid4())
    assert provider.discovery_requests == 0 and not SingleSignOnLink.objects.exists()


def test_removing_last_lab_role_leaves_no_role_or_admin_access(client, staff, provider):
    from django.core.exceptions import PermissionDenied

    from accounts.roles import require_staff

    password_sign_in(client, staff)
    answer_link(client, client.post(reverse(OWNER_PAGE), {"confirm_password": PASSWORD}))
    client.logout()
    staff.groups.clear()
    with pytest.raises(PermissionDenied):
        require_staff(staff)
    # Account kind is immutable here. The handoff permits this active, roleless staff
    # account to authenticate with its existing link; it acquires no role by doing so.
    assert sign_in(client)["Location"] == "/"
    assert client.session["_auth_user_id"] == str(staff.pk)
    assert client.get(reverse("admin:index")).status_code in (302, 403)
    with pytest.raises(PermissionDenied):
        require_staff(User.objects.get(pk=staff.pk))


def test_admin_unlink_ignores_external_return_fields(client, staff, make_user, provider):
    from urllib.parse import urlencode

    admin = make_user("cedar-root", is_superuser=True, is_staff=True)
    password_sign_in(client, admin)
    address = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    for target in ("https://outside.invalid/return", "//outside.invalid", "/\\outside.invalid"):
        link = old_link(staff, provider)
        query = {"next": target, "return": target, "return_to": target, "redirect_uri": target}
        response = client.post(
            address + "?" + urlencode(query),
            {
                "confirm_password": PASSWORD,
                "reason": "Retired identity.",
                "drawn": link.pk,
                **query,
            },
        )
        assert response["Location"] == reverse("admin:accounts_user_change", args=[staff.pk])


def test_stale_admin_unlink_form_offers_an_action_that_can_be_retried(
    client, staff, make_user, provider
):
    first = old_link(staff, provider)
    root = make_user("cedar-root", is_superuser=True, is_staff=True)
    password_sign_in(client, root)
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert client.get(url).context["link"].pk == first.pk
    sso.unlink_own(actor=staff, drawn=first.pk)
    second = old_link(staff, provider)
    reason = "The link is being retired."
    refused = client.post(url, {"drawn": first.pk, "confirm_password": PASSWORD, "reason": reason})
    assert refused.status_code == 200
    assert sso.CHANGED_MEANWHILE in refused.content.decode() and reason in refused.content.decode()
    assert refused.context["link"].pk == second.pk
    # The offered action now describes the replacement and the reason is preserved.
    assert int(refused.context["form"]["drawn"].value()) == second.pk


def test_refused_sign_in_discards_an_earlier_incomplete_sign_in(client, provider, staff):
    old_link(staff, provider)
    TOTP.activate(staff, generate_totp_secret())
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    assert stagekit.LOGIN_SESSION_KEY in client.session
    # The next ordinary provider round trip identifies nobody linked here.
    provider.next_subject = "synthetic-unlinked-subject"
    refusal = sign_in(client)
    assert refusal["Location"] == reverse("account_login")
    assert [str(m) for m in get_messages(refusal.wsgi_request)] == [sso.NOT_SIGNED_IN]
    assert not AccountSession.objects.filter(user=staff, ended_at__isnull=True).exists()
    pending = stagekit.get_pending_stage(refusal.wsgi_request)
    assert (pending.urlname if pending else None) is None
    assert {stagekit.LOGIN_SESSION_KEY, AUTHENTICATION_METHODS_SESSION_KEY}.isdisjoint(
        client.session.keys()
    )


def test_ending_a_link_during_mfa_returns_the_same_refusal_immediately(
    client, provider, staff, make_user
):
    link = old_link(staff, provider)
    secret = generate_totp_secret()
    TOTP.activate(staff, secret)
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    root = make_user("cedar-manager", is_staff=True, is_superuser=True)
    sso.unlink_by_administrator(
        actor=root, account_id=staff.pk, drawn=link.pk, reason="Identity retired."
    )
    reply = client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    assert link_events(sso.REFUSED_ACTION).filter(object_id=str(staff.pk)).count() == 1
    assert not AccountSession.objects.filter(user=staff, ended_at__isnull=True).exists()
    assert (
        reply["Location"],
        "_auth_user_id" in client.session,
        [str(m) for m in get_messages(reply.wsgi_request)],
    ) == (reverse("account_login"), False, [sso.NOT_SIGNED_IN])


def test_local_mfa_stage_keeps_authenticated_pages_closed(client, staff, provider):
    old_link(staff, provider)
    TOTP.activate(staff, generate_totp_secret())
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    for route in ("dashboard", "account-sign-ins", "account-sessions", OWNER_PAGE, "admin:index"):
        reply = client.get(reverse(route))
        assert reply.status_code in (302, 403)
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.filter(user=staff).exists()


def test_help_qualifies_the_audit_promise_for_unlinked_identities(client, provider):
    from core.page_docs import document_for_route

    result = sign_in(client)
    assert result["Location"] == reverse("account_login")
    assert not link_events(sso.REFUSED_ACTION).exists()
    for route in (OWNER_PAGE, "admin:accounts_user_single_sign_on"):
        help_text = str(document_for_route(route)["sections"])
        assert "each refused one are audit events on the account" not in help_text


def test_owner_help_qualifies_the_local_mfa_step_when_the_provider_supplies_it(
    client, provider, staff, settings
):
    from core.page_docs import document_for_route

    settings.OIDC_SECOND_FACTOR_AT_PROVIDER = True
    old_link(staff, provider)
    TOTP.activate(staff, generate_totp_secret())
    completed = sign_in(client)
    assert completed["Location"] == reverse("dashboard")
    assert client.session["_auth_user_id"] == str(staff.pk)
    task = next(
        task
        for task in document_for_route(OWNER_PAGE)["tasks"]
        if task["title"] == "Sign in through the provider"
    )
    assert (
        "If your account has an authenticator app you are then asked for its code, "
        "as after a password." not in task["steps"]
    )


def test_database_preserves_the_order_of_link_history_dates(provider, staff):
    link = old_link(staff, provider)
    before_creation = link.linked_at - timedelta(minutes=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        SingleSignOnLink.objects.filter(pk=link.pk).update(unlinked_at=before_creation)


def test_session_binding_keeps_other_signed_in_accounts_separate(
    client, staff, make_user, provider
):
    from django.test import Client

    password_sign_in(client, staff)
    other = Client()
    colleague = make_user("cedar-colleague", "pathologist")
    password_sign_in(other, colleague)
    begin = client.post(reverse(OWNER_PAGE), {"confirm_password": PASSWORD})
    page = client.get(begin["Location"])
    result = other.get(local(at_provider(page.context["continue_url"])))
    assert result.status_code == 302
    assert not SingleSignOnLink.objects.exists()
    assert not link_events(sso.LINKED).exists()
    assert client.session["_auth_user_id"] == str(staff.pk)
    assert other.session["_auth_user_id"] == str(colleague.pk)


def test_previous_provider_link_does_not_match_even_when_the_subject_stays_the_same(
    client, staff, provider
):
    previous = SingleSignOnLink.objects.create(
        user=staff, issuer="https://former.example.invalid", subject=SSO_SUBJECT
    )
    assert sign_in(client)["Location"] == reverse("account_login")
    assert "_auth_user_id" not in client.session
    previous.refresh_from_db()
    assert previous.last_used_at is None and previous.unlinked_at is None


@pytest.mark.parametrize("route", [OWNER_PAGE, "account-sso-start", "account-sso-callback"])
def test_disabled_routes_answer_not_found_with_browser_csrf_enforcement(settings, route):
    from django.test import Client

    settings.SINGLE_SIGN_ON = False
    assert Client(enforce_csrf_checks=True).post(reverse(route)).status_code == 404
