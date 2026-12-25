"""Single sign-on links (accounts.single_sign_on): only the owner links, the owner or a superuser
unlinks, a link ended while a sign-in is under way refuses it, the database keeps every link, and
the account's other rules (a password marked as compromised) still apply to a session started
through the provider. Real concurrent transactions on PostgreSQL where the order matters."""

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client as BrowserClient
from django.urls import reverse

from accounts import single_sign_on as sso
from accounts.models import AccountSession, CompromisedPassword, SingleSignOnLink
from core.models import AuditEvent

from .test_confirm_identity import code_for
from .test_single_sign_on import (
    SUBJECT,
    audit,
    link_account,
    password_sign_in,
    sign_in,
    signed_in_as,
)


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


WAIT = 15


def other_thread(pool, function):
    def run():
        try:
            return function()
        finally:
            connections.close_all()

    return pool.submit(run)


def blocked(future, seconds=0.8):
    time.sleep(seconds)
    return not future.done()


def identity(issuer, subject=SUBJECT, label="pat.example"):
    return sso.Identity(issuer, subject, label)


def pending_for(user, session_id):
    return {"purpose": sso.LINK, "user": user.pk, "session": str(session_id)}


# --- The owner links and unlinks -----------------------------------------------------------------


@pytest.mark.django_db
def test_the_owner_unlinks_and_the_link_is_kept_ended(client, provider, staff):
    password_sign_in(client, staff)
    link_account(client, staff, provider)
    link = SingleSignOnLink.objects.get(user=staff)
    response = client.post(reverse("account-single-sign-on"), {"drawn": link.pk})
    assert response["Location"] == reverse("account-single-sign-on")
    link.refresh_from_db()
    assert link.unlinked_at is not None
    (event,) = audit(staff, sso.UNLINKED)
    assert event.actor_id == staff.pk
    assert (
        event.before["single_sign_on"] == "linked" and event.after["single_sign_on"] == "unlinked"
    )
    assert SUBJECT not in str(event.before) + str(event.after)
    # Unlinking does not sign this session out; the provider no longer signs the account in.
    assert client.get(reverse("account-single-sign-on")).status_code == 200
    other = BrowserClient()
    sign_in(other)
    assert signed_in_as(other) is None
    # The owner can link again: a new link, the old one kept.
    link_account(client, staff, provider)
    assert SingleSignOnLink.objects.filter(user=staff).count() == 2


@pytest.mark.django_db
def test_unlinking_a_link_other_than_the_one_shown_is_refused(client, provider, staff):
    password_sign_in(client, staff)
    link_account(client, staff, provider)
    link = SingleSignOnLink.objects.get(user=staff)
    page = client.post(reverse("account-single-sign-on"), {"drawn": link.pk + 1000})
    assert page.status_code == 200
    assert sso.CHANGED_MEANWHILE in page.content.decode()
    link.refresh_from_db()
    assert link.unlinked_at is None
    assert not audit(staff, sso.UNLINKED)


@pytest.mark.django_db
def test_an_account_already_linked_is_refused_before_leaving_for_the_provider(
    client, provider, staff
):
    password_sign_in(client, staff)
    link_account(client, staff, provider)
    asked = len(provider.authorize_requests)
    with pytest.raises(ValidationError, match="already linked"):
        sso.start_link(actor=staff, session_id=uuid.uuid4())
    assert len(provider.authorize_requests) == asked


@pytest.mark.django_db
def test_an_identity_linked_to_another_account_is_refused(client, provider, staff, make_user):
    someone = make_user("other-owner", "billing")
    SingleSignOnLink.objects.create(user=someone, issuer=provider.issuer, subject=SUBJECT)
    password_sign_in(client, staff)
    response = link_account(client, staff, provider)
    assert response["Location"] == reverse("account-single-sign-on")
    assert not SingleSignOnLink.objects.filter(user=staff).exists()
    page = client.get(reverse("account-single-sign-on")).content.decode()
    assert "already linked to another account" in page
    assert someone.username not in page


@pytest.mark.django_db
def test_a_link_answer_for_another_session_or_signed_out_links_nothing(client, provider, staff):
    password_sign_in(client, staff)
    response = client.post(reverse("account-single-sign-on"))
    assert response.status_code == 302
    pending = client.session[sso.PENDING_KEY]
    found = identity(provider.issuer)
    with pytest.raises(PermissionDenied):
        sso.link(actor=staff, pending=pending, found=found, session_id=uuid.uuid4())
    # Nobody else's account, even an administrator acting with the owner's request.
    with pytest.raises(PermissionDenied):
        sso.link(
            actor=staff,
            pending={**pending, "user": staff.pk + 1},
            found=found,
            session_id=pending["session"],
        )
    assert not SingleSignOnLink.objects.exists()


@pytest.mark.django_db
def test_an_administrator_cannot_link_anyone_elses_account(provider, staff, make_user):
    root = make_user("root-admin", "admin", is_superuser=True, is_staff=True)
    session = uuid.uuid4()
    with pytest.raises(PermissionDenied):
        sso.link(
            actor=root,
            pending=pending_for(staff, session),
            found=identity(provider.issuer),
            session_id=session,
        )
    assert not SingleSignOnLink.objects.exists()
    # The admin console offers no way to link: its single sign-on page only unlinks.
    admin = BrowserClient()
    admin.force_login(root)
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert sso.NOT_LINKED in admin.get(url).content.decode()
    assert admin.post(url, {"reason": "Link them.", "drawn": 1}).status_code == 200
    assert not SingleSignOnLink.objects.exists()


@pytest.mark.django_db
def test_a_portal_account_cannot_open_or_post_the_page(provider, make_user):
    from clients.models import Client as Organization

    portal = make_user("portal-owner", client=Organization.objects.create(name="Example Clinic"))
    browser = BrowserClient()
    browser.force_login(portal)
    assert browser.get(reverse("account-single-sign-on")).status_code == 403
    assert browser.post(reverse("account-single-sign-on")).status_code == 403
    with pytest.raises(PermissionDenied):
        sso.start_link(actor=portal, session_id=uuid.uuid4())
    session = uuid.uuid4()
    with pytest.raises(PermissionDenied):
        sso.link(
            actor=portal,
            pending=pending_for(portal, session),
            found=identity(provider.issuer),
            session_id=session,
        )
    assert not SingleSignOnLink.objects.exists()
    assert "Single sign-on" not in browser.get("/portal/").content.decode()


@pytest.mark.django_db
def test_a_shared_demonstration_account_is_shown_and_never_linked(provider, make_user):
    shared = make_user("shared-demo", "histotechnologist", credentials_locked=True)
    browser = BrowserClient()
    browser.force_login(shared)
    page = browser.get(reverse("account-single-sign-on"))
    assert page.status_code == 200
    assert "cannot be linked" in page.content.decode()
    assert browser.post(reverse("account-single-sign-on")).status_code == 403
    assert not SingleSignOnLink.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_linking_and_unlinking_are_refused_at_a_stricter_isolation(provider, staff):
    session = uuid.uuid4()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            sso.link(
                actor=staff,
                pending=pending_for(staff, session),
                found=identity(provider.issuer),
                session_id=session,
            )
    assert not SingleSignOnLink.objects.exists()


# --- A superuser unlinks in the admin console ----------------------------------------------------


@pytest.mark.django_db
def test_a_superuser_unlinks_another_account_with_a_reason(provider, staff, make_user):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    admin = BrowserClient()
    admin.force_login(root)
    change = admin.get(reverse("admin:accounts_user_change", args=[staff.pk])).content.decode()
    assert "field-single_sign_on" in change and "Unlink" in change
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    refused = admin.post(url, {"reason": "", "drawn": link.pk})
    assert refused.status_code == 200
    link.refresh_from_db()
    assert link.unlinked_at is None
    done = admin.post(url, {"reason": "The identity was reassigned.", "drawn": link.pk})
    assert done["Location"] == reverse("admin:accounts_user_change", args=[staff.pk])
    link.refresh_from_db()
    assert link.unlinked_at is not None
    (event,) = audit(staff, sso.UNLINKED)
    assert event.actor_id == root.pk and event.reason == "The identity was reassigned."


@pytest.mark.django_db
def test_only_a_superuser_who_manages_accounts_unlinks(provider, staff, make_user):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    lab_admin = make_user("lab-admin", "admin", is_staff=True)
    browser = BrowserClient()
    browser.force_login(lab_admin)
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert browser.post(url, {"reason": "x", "drawn": link.pk}).status_code in (302, 403)
    with pytest.raises(PermissionDenied):
        sso.unlink_by_administrator(actor=lab_admin, account_id=staff.pk, drawn=link.pk, reason="x")
    link.refresh_from_db()
    assert link.unlinked_at is None


@pytest.mark.django_db
def test_the_admin_console_shows_nothing_of_single_sign_on_unless_configured(staff, make_user):
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    admin = BrowserClient()
    admin.force_login(root)
    change = admin.get(reverse("admin:accounts_user_change", args=[staff.pk])).content.decode()
    assert "field-single_sign_on" not in change
    url = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert admin.get(url).status_code == 404


# --- The rules of a session started through the provider ------------------------------------------


@pytest.mark.django_db
def test_a_link_ended_during_the_second_factor_step_refuses_the_session(
    client, provider, staff, make_user
):
    secret = generate_totp_secret()
    TOTP.activate(staff, secret)
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    sso.unlink_by_administrator(actor=root, account_id=staff.pk, drawn=link.pk, reason="Moved.")
    client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    session = AccountSession.objects.get(user=staff)
    assert session.ending == AccountSession.Ending.SINGLE_SIGN_ON_REFUSED
    assert session.ended_at is not None
    assert client.get("/")["Location"].startswith(reverse("account_login"))
    assert signed_in_as(client) is None
    (refused,) = audit(staff, sso.REFUSED_ACTION)
    assert refused.after["refused"] == AccountSession.Ending.SINGLE_SIGN_ON_REFUSED


@pytest.mark.django_db
def test_an_account_deactivated_during_the_second_factor_step_is_refused(client, provider, staff):
    secret = generate_totp_secret()
    TOTP.activate(staff, secret)
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    assert sign_in(client)["Location"] == reverse("mfa_authenticate")
    staff.is_active = False
    staff.save()
    client.post(reverse("mfa_authenticate"), {"code": code_for(secret)})
    for _ in range(2):
        assert client.get("/clients/")["Location"].startswith(reverse("account_login"))
    session = AccountSession.objects.get(user=staff)
    assert session.ending == AccountSession.Ending.DEACTIVATED
    (refused,) = audit(staff, sso.REFUSED_ACTION)
    assert refused.after["refused"] == AccountSession.Ending.DEACTIVATED


@pytest.mark.django_db
def test_a_password_marked_as_compromised_sends_the_session_to_choose_a_new_one(
    client, provider, staff, make_user
):
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    CompromisedPassword.objects.create(
        user=staff, marked_by=root, reason="Synthetic test.", password=staff.password
    )
    sign_in(client)
    assert signed_in_as(client) == str(staff.pk)
    assert client.get("/clients/")["Location"] == reverse("account-new-password")


@pytest.mark.django_db
def test_sign_in_history_names_single_sign_on(client, provider, staff):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    sign_in(client)
    page = client.get(reverse("account-sign-ins")).content.decode()
    assert "Single sign-on" in page


# --- Concurrency (real transactions) -------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_accounts_linking_one_identity_at_once_get_one_link(provider, make_user):
    first, second = make_user("owner-a", "billing"), make_user("owner-b", "billing")
    start = threading.Barrier(2)

    def link(user):
        session = uuid.uuid4()
        start.wait(WAIT)
        try:
            sso.link(
                actor=user,
                pending=pending_for(user, session),
                found=identity(provider.issuer),
                session_id=session,
            )
            return "linked"
        except ValidationError as error:
            return error.messages[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [other_thread(pool, lambda u=u: link(u)) for u in (first, second)]
        outcomes = sorted(future.result(WAIT) for future in results)
    assert outcomes[1] == "linked"
    assert "already linked to another account" in outcomes[0]
    assert SingleSignOnLink.objects.filter(unlinked_at__isnull=True).count() == 1
    assert AuditEvent.objects.filter(action=sso.LINKED).count() == 1


@pytest.mark.django_db(transaction=True)
def test_one_owner_linking_twice_at_once_gets_one_link(provider, make_user):
    owner = make_user("owner-a", "billing")
    start = threading.Barrier(2)

    def link(subject):
        session = uuid.uuid4()
        start.wait(WAIT)
        try:
            sso.link(
                actor=owner,
                pending=pending_for(owner, session),
                found=identity(provider.issuer, subject),
                session_id=session,
            )
            return "linked"
        except ValidationError as error:
            return error.messages[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [other_thread(pool, lambda s=s: link(s)) for s in ("subject-1", "subject-2")]
        outcomes = sorted(future.result(WAIT) for future in results)
    assert outcomes == [sso.ALREADY_LINKED, "linked"]
    assert SingleSignOnLink.objects.filter(user=owner).count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_session_start_waits_for_an_unlink_under_way_and_is_refused(provider, staff, make_user):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    locked, release = threading.Event(), threading.Event()

    def unlink():
        with transaction.atomic():
            sso.unlink_by_administrator(
                actor=root, account_id=staff.pk, drawn=link.pk, reason="Reassigned."
            )
            locked.set()
            assert release.wait(WAIT)

    def session_start():
        with transaction.atomic():
            type(staff).objects.select_for_update(no_key=True).filter(pk=staff.pk).exists()
            return sso.signing_in(staff, link.pk)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = other_thread(pool, unlink)
        assert locked.wait(WAIT)
        second = other_thread(pool, session_start)
        assert blocked(second)
        release.set()
        first.result(WAIT)
        assert second.result(WAIT) is None
    link.refresh_from_db()
    assert link.unlinked_at is not None and link.last_used_at is None


@pytest.mark.django_db(transaction=True)
def test_an_unlink_waits_for_a_session_start_under_way_and_then_ends_the_link(
    provider, staff, make_user
):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    root = make_user("root-admin", is_superuser=True, is_staff=True)
    locked, release = threading.Event(), threading.Event()

    def session_start():
        with transaction.atomic():
            type(staff).objects.select_for_update(no_key=True).filter(pk=staff.pk).exists()
            found = sso.signing_in(staff, link.pk)
            locked.set()
            assert release.wait(WAIT)
            return found

    def unlink():
        return sso.unlink_by_administrator(
            actor=root, account_id=staff.pk, drawn=link.pk, reason="Reassigned."
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = other_thread(pool, session_start)
        assert locked.wait(WAIT)
        second = other_thread(pool, unlink)
        assert blocked(second)
        release.set()
        assert first.result(WAIT) == link.pk
        second.result(WAIT)
    link.refresh_from_db()
    assert link.last_used_at is not None and link.unlinked_at is not None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("run", [1, 2, 3])
def test_linking_unlinking_and_signing_in_at_once_never_deadlock(provider, make_user, run):
    owners = [make_user(f"stress-{run}-{n}", "histotechnologist") for n in range(4)]
    root = make_user(f"stress-root-{run}", is_superuser=True, is_staff=True)
    errors = []

    def cycle(owner, n):
        for step in range(5):
            session = uuid.uuid4()
            subject = f"shared-{step % 2}"
            try:
                created = sso.link(
                    actor=owner,
                    pending=pending_for(owner, session),
                    found=identity(provider.issuer, subject),
                    session_id=session,
                )
            except ValidationError:
                continue
            except DatabaseError as error:
                errors.append(error)
                continue
            try:
                with transaction.atomic():
                    type(owner).objects.select_for_update(no_key=True).filter(pk=owner.pk).exists()
                    sso.signing_in(owner, created.pk)
                if (n + step) % 2:
                    sso.unlink_by_administrator(
                        actor=root, account_id=owner.pk, drawn=created.pk, reason="Stress."
                    )
                else:
                    sso.unlink_own(actor=owner, drawn=created.pk)
            except ValidationError:
                pass
            except DatabaseError as error:
                errors.append(error)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [other_thread(pool, lambda o=o, n=n: cycle(o, n)) for n, o in enumerate(owners)]
        for future in futures:
            future.result(60)
    assert errors == []
    assert SingleSignOnLink.objects.filter(unlinked_at__isnull=True).count() <= 2


# --- The database keeps every link ---------------------------------------------------------------


def refused_sql(statement, params, match):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(statement, params)


@pytest.mark.django_db
def test_the_database_refuses_to_delete_or_rewrite_a_link(provider, staff, make_user):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    other = make_user("other-owner", "billing")
    refused_sql(
        "DELETE FROM accounts_singlesignonlink WHERE id = %s", [link.pk], "cannot be deleted"
    )
    for column, value in (
        ("subject", "someone-else"),
        ("issuer", "https://other.example"),
        ("user_id", other.pk),
        ("label", "renamed"),
        ("linked_at", "2020-01-01T00:00:00Z"),
    ):
        refused_sql(
            f"UPDATE accounts_singlesignonlink SET {column} = %s WHERE id = %s",
            [value, link.pk],
            "cannot change",
        )
    link.refresh_from_db()
    SingleSignOnLink.objects.filter(pk=link.pk).update(
        last_used_at=link.linked_at + timedelta(minutes=1)
    )
    SingleSignOnLink.objects.filter(pk=link.pk).update(
        unlinked_at=link.linked_at + timedelta(minutes=2)
    )
    # The database keeps the dates in order: no end and no last use before the start.
    other = SingleSignOnLink.objects.create(
        user=make_user("dates-owner"), issuer="https://x.example", subject="dates"
    )
    other.refresh_from_db()
    for column in ("unlinked_at", "last_used_at"):
        with pytest.raises(IntegrityError), transaction.atomic():
            SingleSignOnLink.objects.filter(pk=other.pk).update(
                **{column: other.linked_at - timedelta(minutes=1)}
            )
    refused_sql(
        "UPDATE accounts_singlesignonlink SET unlinked_at = NULL WHERE id = %s",
        [link.pk],
        "has ended cannot change",
    )
    refused_sql(
        "UPDATE accounts_singlesignonlink SET last_used_at = now() WHERE id = %s",
        [link.pk],
        "has ended cannot change",
    )


@pytest.mark.django_db
def test_the_database_allows_one_open_link_per_account_and_per_identity(provider, staff, make_user):
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    other = make_user("other-owner", "billing")
    with pytest.raises(IntegrityError), transaction.atomic():
        SingleSignOnLink.objects.create(user=other, issuer=provider.issuer, subject=SUBJECT)
    with pytest.raises(IntegrityError), transaction.atomic():
        SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject="another")
    with pytest.raises(IntegrityError), transaction.atomic():
        SingleSignOnLink.objects.create(user=other, issuer=provider.issuer, subject="")


@pytest.mark.django_db(transaction=True)
def test_reversing_the_migration_is_refused_while_a_link_or_its_history_exists(provider, staff):
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("accounts", "0009_authorize_disposal")]
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    try:
        with pytest.raises(DatabaseError, match="0010_single_sign_on cannot be unapplied"):
            executor.migrate(before)
        assert SingleSignOnLink.objects.filter(pk=link.pk).exists()
    finally:
        MigrationExecutor(connection).migrate(latest)
    refused_sql(
        "DELETE FROM accounts_singlesignonlink WHERE id = %s", [link.pk], "cannot be deleted"
    )


@pytest.mark.django_db(transaction=True)
def test_an_empty_database_reverses_and_reapplies_the_migration_cleanly():
    assert not SingleSignOnLink.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="account.single_sign_on_").exists()
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("accounts", "0009_authorize_disposal")])
        assert "accounts_singlesignonlink" not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert "accounts_singlesignonlink" in connection.introspection.table_names()


@pytest.mark.django_db
@pytest.mark.parametrize("drawn", [True, "1", 1.0, None, 0, -3])
def test_the_link_shown_must_be_a_real_id(provider, staff, drawn):
    link = SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SUBJECT)
    with pytest.raises(ValidationError, match="changed while this page was open"):
        sso.unlink_own(actor=staff, drawn=drawn)
    link.refresh_from_db()
    assert link.unlinked_at is None
