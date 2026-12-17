"""Only eligible mailboxes get a case-number notice after a real synthetic sign-out."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.mail import EmailMessage
from django.db import connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.acting import close_access
from accounts.models import User
from clients.models import (
    ClientContact,
    ClientSite,
    PortalAccess,
    ReportNoticePreference,
    Responsibility,
)
from clients.portal_cases import portal_cases
from clients.report_preferences import change_preference, preference_for
from core import demo
from core.audit import record_event
from core.concurrency import record_token
from core.models import AccessRecord
from histology.tests.helpers import accession_case
from jobs import outbox, report_notices
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.registry import REPORT_READY, REPORT_READY_EVENT
from jobs.tests.conftest import DUMMY, LOCMEM
from jobs.tests.test_outbox_follow_ups import independent, writer_waits
from reports.tests.conftest import IDENTIFIER_VALUE, nothing_signed, sign
from reports.tests.test_concurrency import race, seen_of, signing

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


@pytest.fixture(autouse=True)
def memory_only(settings):
    settings.EMAIL_BACKEND = LOCMEM
    settings.PUBLIC_URL = "https://laboratory.example.invalid"


@pytest.fixture
def case(request, accessioner, accession_args, punch, formalin, clinician, clinic_site):
    return accession_case(
        actor=accessioner,
        **accession_args(
            site=clinic_site if getattr(request, "param", True) else None,
            ordering_clinician=clinician,
            submitter_reference="Example-private-reference",
            parts=[
                {"site_text": "Skin, left forearm", "procedure": punch, "fixative": formalin},
                {"site_text": "Skin, right shoulder", "procedure": punch, "fixative": formalin},
            ],
        ),
    )


@pytest.fixture
def reader(make_user, clinic):
    user = make_user("portal-reader", client=clinic)
    PortalAccess.objects.create(user=user, client=clinic, whole_organization=True)
    return user


@pytest.fixture
def contact(clinic):
    return ClientContact.objects.create(
        client=clinic,
        name="Results coordinator",
        email="results@example.invalid",
        responsibilities=[Responsibility.RESULTS, Responsibility.BILLING],
    )


@pytest.fixture
def other_site(clinic):
    return ClientSite.objects.create(name="Second office", client=clinic)


def switch(account):
    return change_preference(actor=account, expected=record_token(preference_for(account)))


def addresses(mailoutbox):
    return sorted(message.to[0] for message in mailoutbox)


@pytest.mark.parametrize("case", [True, False], indirect=True, ids=["site", "whole-only"])
def test_signing_queues_only_current_readers_and_results_contacts(
    reader,
    contact,
    clinic_site,
    other_site,
    clinic,
    other_clinic,
    signer,
    drafted,
    identified,
    clinician,
    make_user,
    lab,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    linked = reader.portal_access
    linked.contact = contact
    linked.save()
    clinician.email = "ordering@example.invalid"
    clinician.save(update_fields=["email"])
    for name, site, grant_client, last in (
        ("one-site", clinic_site, clinic, None),
        ("wrong-site", other_site, clinic, None),
        ("ended", clinic_site, clinic, timezone.now() - timedelta(days=1)),
        ("empty", None, clinic, None),
        ("old-grant", None, other_clinic, None),
    ):
        user = make_user(name, client=clinic)
        access = PortalAccess.objects.create(
            user=user, client=grant_client, whole_organization=name == "old-grant", ends_at=last
        )
        if site:
            access.sites.add(site)
    make_user("no-grant", client=clinic)
    for account in (
        make_user("inactive", client=clinic, is_active=False),
        make_user("other", client=other_clinic),
        make_user("bad-email", client=clinic),
        make_user("left-off", client=clinic),
    ):
        PortalAccess.objects.create(user=account, client=account.client, whole_organization=True)
        if account.username == "left-off":
            switch(account)
        if account.username == "bad-email":
            User.objects.filter(pk=account.pk).update(email="invalid")
    for label, client, email, active, responsibilities, site in (
        ("Site results", clinic, "site@example.invalid", True, ["results"], clinic_site),
        ("Other site", clinic, "elsewhere@example.invalid", True, ["results"], other_site),
        ("Phone only", clinic, "", True, ["results"], None),
        ("Role only", clinic, "role@example.invalid", True, ["ordering", "billing"], None),
        ("Inactive", clinic, "former@example.invalid", False, ["results"], None),
        ("Other", other_clinic, "other@example.invalid", True, ["results"], None),
        ("Bad address", clinic, "a@example.invalid, b@example.invalid", True, ["results"], None),
    ):
        row = ClientContact.objects.create(
            name=label,
            role="Results and reports",
            client=client,
            is_active=active,
            email=email,
            phone="555-0100",
            responsibilities=responsibilities,
        )
        if site:
            row.sites.add(site)
    with django_capture_on_commit_callbacks(execute=True):
        signed = sign(signer, drafted)
        notices = list(Notice.objects.filter(topic=REPORT_READY))
        assert not mailoutbox and all(n.status == NoticeStatus.WAITING for n in notices)
    wanted = [reader.email, contact.email]
    if drafted.site_id:
        wanted += ["site@example.invalid", "one-site@example.invalid"]
    assert addresses(mailoutbox) == sorted(wanted)
    assert len(notices) == len(wanted)
    for notice in notices:
        assert notice.object_id == signed.pk and notice.reference == drafted.number
        assert notice.events == [REPORT_READY_EVENT] and notice.data == {}
        assert bool(notice.contact_id) != bool(notice.recipient_id)
        if notice.recipient_id:
            assert portal_cases(notice.recipient).filter(pk=drafted.pk).exists()
    assert not AccessRecord.objects.exists()
    for message in mailoutbox:
        assert (
            len(message.to) == 1 and not message.cc and not message.bcc and not message.attachments
        )
        assert message.subject == f"{lab.name} — Report ready"
        assert message.body == (
            f"A report is ready for case {drafted.number}.\n\n"
            f"Sign in to the portal at https://laboratory.example.invalid{reverse('portal:home')}\n"
        )
        for private in (
            signed.number,
            identified.family_name,
            IDENTIFIER_VALUE,
            drafted.submitter_reference,
            clinician.family_name,
            clinician.email,
            "Margins clear",
            contact.name,
            reader.username,
        ):
            assert private not in message.body + message.subject


def test_shared_address_gets_one_copy_and_an_opt_out_blocks_other_routes(
    reader, contact, clinic, make_user, signer, drafted, mailoutbox
):
    for mailbox in (reader.email.upper(), contact.email.upper(), "left-off@example.invalid"):
        ClientContact.objects.create(
            client=clinic, name="Shared desk", email=mailbox, responsibilities=["results"]
        )
    off = make_user("left-off", client=clinic)
    switch(off)
    sign(signer, drafted)
    assert set(Notice.objects.values_list("recipient_id", "contact_id")) == {
        (reader.pk, None),
        (None, contact.pk),
    }
    assert outbox.deliver_due()["sent"] == 2
    assert addresses(mailoutbox) == sorted([reader.email, contact.email])


def test_new_addresses_are_checked_for_opt_out_before_retry(
    reader, contact, clinic, make_user, signer, drafted, mailoutbox
):
    sign(signer, drafted)
    off = make_user("left-off", client=clinic)
    switch(off)
    ClientContact.objects.filter(pk=contact.pk).update(email=off.email.upper())
    switch(reader)
    assert outbox.deliver_due()["not_sent"] == 2
    assert not mailoutbox


def test_an_account_added_later_never_replaces_the_only_queued_contact(
    contact, clinic, signer, drafted, mailoutbox
):
    sign(signer, drafted)
    assert Notice.objects.get().contact == contact
    reader = User.objects.create_user("later", email=contact.email.upper(), client=clinic)
    PortalAccess.objects.create(user=reader, client=clinic, whole_organization=True)
    assert outbox.deliver_due()["sent"] == 1
    assert addresses(mailoutbox) == [contact.email]


@pytest.mark.parametrize("first", ["account", "contact"])
def test_converging_addresses_send_once_even_if_one_already_sent(
    first, reader, contact, signer, drafted, mailoutbox
):
    sign(signer, drafted)
    if first == "contact":
        assert outbox.attempt(Notice.objects.get(contact=contact).pk) == "sent"
        User.objects.filter(pk=reader.pk).update(email=contact.email.upper())
    else:
        ClientContact.objects.filter(pk=contact.pk).update(email=reader.email.upper())
    outbox.deliver_due()
    assert len(mailoutbox) == 1
    assert Notice.objects.filter(status=NoticeStatus.SENT).count() == 1
    assert (
        Notice.objects.get(status=NoticeStatus.NOT_SENT).not_sent_reason
        == NotSentReason.NO_LONGER_APPLIES
    )


@pytest.mark.parametrize("move_waiting_to_delivered", [False, True], ids=["different", "same"])
def test_delivered_mailbox_survives_directory_edits_and_key_rotation(
    move_waiting_to_delivered, reader, contact, signer, drafted, settings, mailoutbox, caplog
):
    version = sign(signer, drafted)
    first = Notice.objects.get(recipient=reader)
    second = Notice.objects.get(contact=contact)
    assert not first.mailbox_marker and not second.mailbox_marker
    assert outbox.attempt(first.pk) == "sent"
    first.refresh_from_db()
    assert first.data == {} and first.events == [REPORT_READY_EVENT]
    assert len(first.mailbox_marker) == 64 and first.mailbox_marker not in caplog.text
    assert first.mailbox_marker not in mailoutbox[0].body + mailoutbox[0].subject
    assert first.mailbox_marker != report_notices._delivery_marker(version.pk + 1, reader.email)
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = "synthetic-new-key-for-the-rotation-test"
    User.objects.filter(pk=reader.pk).update(email=contact.email.upper())
    if move_waiting_to_delivered:
        # The contact now uses the address that received the first copy.
        ClientContact.objects.filter(pk=contact.pk).update(email=f" \t{reader.email.upper()} ")
        assert outbox.attempt(second.pk) == "not_sent"
        assert addresses(mailoutbox) == [reader.email]
    else:
        # The first account now uses the contact's address, which has received nothing.
        assert outbox.attempt(second.pk) == "sent"
        assert addresses(mailoutbox) == sorted([reader.email, contact.email])
    second.refresh_from_db()
    assert bool(second.mailbox_marker) == (second.status == NoticeStatus.SENT)


def test_a_waiting_account_never_displaces_an_eligible_contact(
    reader, contact, signer, drafted, mailoutbox
):
    sign(signer, drafted)
    ClientContact.objects.filter(pk=contact.pk).update(email=reader.email.upper())
    account = Notice.objects.get(recipient=reader)
    other = Notice.objects.get(contact=contact)
    assert outbox.attempt(other.pk) == "sent"
    PortalAccess.objects.filter(user=reader).update(whole_organization=False)
    assert outbox.attempt(account.pk) == "not_sent"
    assert addresses(mailoutbox) == [reader.email.upper()]


@pytest.mark.django_db(transaction=True)
def test_two_workers_cannot_send_to_addresses_converging_during_delivery(
    reader, contact, signer, drafted, mailoutbox, monkeypatch
):
    with monkeypatch.context() as patch:
        patch.setattr(outbox, "send_after_commit", lambda ids: None)
        sign(signer, drafted)
    first = Notice.objects.get(recipient=reader)
    second = Notice.objects.get(contact=contact)
    original = EmailMessage.send
    outcomes = []

    def during_send(message):
        if message.to == [reader.email]:
            # A separate connection changes the other contact while this notice is in flight.
            independent(
                lambda: ClientContact.objects.filter(pk=contact.pk).update(
                    email=reader.email.upper()
                )
            )
            outcomes.append(independent(lambda: outbox.attempt(second.pk)))
        return original(message)

    monkeypatch.setattr(EmailMessage, "send", during_send)
    assert outbox.attempt(first.pk) == "sent"
    assert outcomes == ["busy"]
    second.refresh_from_db()
    assert second.status == NoticeStatus.WAITING and second.attempts == 0
    assert outbox.attempt(second.pk, now=second.next_attempt_at) == "not_sent"
    assert addresses(mailoutbox) == [reader.email]


def test_changed_authorized_addresses_used_on_retry_with_no_details_logged(
    reader, contact, signer, drafted, mailoutbox, monkeypatch, caplog
):
    sign(signer, drafted)

    def unavailable(message):
        raise ConnectionError(f"refused {message.to} {message.body}")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMessage, "send", unavailable)
        assert outbox.deliver_due()["retrying"] == 2
    assert not mailoutbox and "example.invalid" not in caplog.text
    assert (
        Notice.objects.filter(attempts=1, last_error="ConnectionError", mailbox_marker="").count()
        == 2
    )
    User.objects.filter(pk=reader.pk).update(email="changed@example.invalid")
    ClientContact.objects.filter(pk=contact.pk).update(email="other@example.invalid")
    assert outbox.deliver_due(timezone.now() + timedelta(hours=1))["sent"] == 2
    assert addresses(mailoutbox) == ["changed@example.invalid", "other@example.invalid"]


@pytest.mark.parametrize(
    "change",
    ["ended", "moved", "inactive", "withdrawn", "other-site", "inactive-site", "no-address"],
)
def test_queued_routes_losing_scope_are_never_sent(
    change, reader, contact, clinic_site, other_site, other_clinic, signer, drafted, mailoutbox
):
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    contact.sites.add(clinic_site)
    sign(signer, drafted)
    assert Notice.objects.count() == 2
    if change == "ended":
        PortalAccess.objects.filter(pk=grant.pk).update(ends_at=timezone.now() - timedelta(days=1))
        ClientContact.objects.filter(pk=contact.pk).update(responsibilities=[])
    elif change == "moved":
        User.objects.filter(pk=reader.pk).update(client=other_clinic)
        ClientContact.objects.filter(pk=contact.pk).update(client=other_clinic)
    elif change == "inactive":
        User.objects.filter(pk=reader.pk).update(is_active=False)
        ClientContact.objects.filter(pk=contact.pk).update(is_active=False)
    elif change == "withdrawn":
        grant.sites.clear()
        ClientContact.objects.filter(pk=contact.pk).update(responsibilities=["billing"])
    elif change == "other-site":
        grant.sites.set([other_site])
        contact.sites.set([other_site])
    elif change == "inactive-site":
        ClientSite.objects.filter(pk=clinic_site.pk).update(is_active=False)
    else:
        User.objects.filter(pk=reader.pk).update(email="")
        ClientContact.objects.filter(pk=contact.pk).update(email="", phone="555-0199")
    assert outbox.deliver_due()["not_sent"] == 2
    assert not mailoutbox
    assert (
        Notice.objects.filter(not_sent_reason=NotSentReason.NO_LONGER_APPLIES, attempts=0).count()
        == 2
    )


@pytest.mark.parametrize("mode", ["dummy", "sealed", "sealed-later"])
def test_mail_off_is_permanent_even_with_an_enabled_backend(
    mode, settings, reader, contact, signer, drafted, lab, mailoutbox
):
    def seal():
        record_event(
            actor=signer,
            action=demo.SEAL_ACTION,
            obj=lab,
            after={"seal": demo.seal_for(lab, signer)},
        )

    if mode == "dummy":
        settings.EMAIL_BACKEND = DUMMY
    elif mode == "sealed":
        seal()
    sign(signer, drafted)
    if mode == "sealed-later":
        seal()
    else:
        assert Notice.objects.filter(status=NoticeStatus.NOT_SENT).count() == 2
    settings.EMAIL_BACKEND = LOCMEM
    outbox.deliver_due()
    assert not mailoutbox
    assert (
        Notice.objects.filter(
            status=NoticeStatus.NOT_SENT, not_sent_reason=NotSentReason.MAIL_OFF
        ).count()
        == 2
    )


def test_rollback_after_outbox_registration_undoes_the_signature_and_attempts(
    monkeypatch, reader, signer, drafted, mailoutbox, django_capture_on_commit_callbacks
):
    real = outbox.send_after_commit

    def fail(ids):
        real(ids)
        assert Notice.objects.filter(pk__in=ids).count() == 1
        raise RuntimeError("test rollback")

    monkeypatch.setattr(outbox, "send_after_commit", fail)
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError, match="test rollback"),
    ):
        sign(signer, drafted)
    assert nothing_signed() and not Notice.objects.exists() and not mailoutbox


@pytest.mark.django_db(transaction=True)
def test_two_signatures_give_one_committed_delivery_per_mailbox(
    reader,
    contact,
    signer,
    drafted,
    mailoutbox,
):
    seen = seen_of(signer, drafted)
    results = race([signing(signer, drafted, seen), signing(signer, drafted, seen)])
    assert sorted(kind for kind, _ in results) == ["ok", "refused"]
    # The refused signer may hold the case when the first attempt takes its locks.
    assert Notice.objects.count() == 2
    assert not Notice.objects.filter(status=NoticeStatus.WAITING, attempts__gt=0).exists()
    outbox.deliver_due(timezone.now() + timedelta(minutes=2))
    assert Notice.objects.filter(status=NoticeStatus.SENT).count() == 2
    assert addresses(mailoutbox) == sorted([contact.email, reader.email])


@pytest.mark.django_db(transaction=True)
def test_delivery_defers_for_busy_rows_without_counting_an_attempt(
    reader, contact, clinic_site, signer, drafted, mailoutbox, monkeypatch
):
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    contact.sites.add(clinic_site)
    switch(reader)
    switch(reader)
    with monkeypatch.context() as patch:
        patch.setattr(outbox, "send_after_commit", lambda ids: None)
        sign(signer, drafted)
    one = Notice.objects.get(recipient=reader)
    two = Notice.objects.get(contact=contact)

    def attempt(pk):
        try:
            return outbox.attempt(pk, now=timezone.now() + timedelta(days=1))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as workers:
        for notice, row in (
            (one, None),
            (one, reader),
            (one, grant),
            (one, ReportNoticePreference.objects.get()),
            (one, PortalAccess.sites.through.objects.get()),
            (two, contact),
            (two, ClientContact.sites.through.objects.get()),
            (one, clinic_site),
        ):
            with transaction.atomic():
                if row is None:
                    close_access([reader.pk])
                else:
                    type(row).objects.select_for_update().get(pk=row.pk)
                assert workers.submit(attempt, notice.pk).result(timeout=10) == "busy"
            notice.refresh_from_db()
            assert notice.attempts == 0 and notice.status == NoticeStatus.WAITING
            Notice.objects.filter(pk=notice.pk).update(next_attempt_at=timezone.now())
    assert outbox.deliver_due()["sent"] == 2
    assert addresses(mailoutbox) == sorted([contact.email, reader.email])


@pytest.mark.parametrize(
    "origins",
    [
        (
            "",
            "http://example.invalid",
            "https://127.0.0.1",
            "https://[::1]",
            "https://example.invalid/?unexpected",
            "https://account@example.invalid",
        ),
        (
            "https://10.20.30.40",
            "https://169.254.23.4",
            "https://[fe80::1]",
            "https://[fc00::2]",
            "https://100.64.0.1",
            "https://224.0.0.25",
        ),
    ],
    ids=["missing-or-unsafe", "non-public-addresses"],
)
def test_missing_or_unsafe_origin_retries_without_mailing_or_logging_it(
    origins,
    reader,
    signer,
    drafted,
    settings,
    monkeypatch,
    mailoutbox,
    caplog,
):
    settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    sign(signer, drafted)
    notice = Notice.objects.get()
    for origin in origins:
        settings.PUBLIC_URL = origin
        assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "retrying"
        notice.refresh_from_db()
        assert notice.last_error == "InvalidPortalOrigin" and notice.mailbox_marker == ""
        if origin:
            assert origin not in caplog.text
        assert not mailoutbox
    assert "example.invalid" not in caplog.text and "unexpected" not in caplog.text
    settings.PUBLIC_URL = "https://portal.example.invalid:8443/"
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "sent"
    assert "https://portal.example.invalid:8443/portal/" in mailoutbox[0].body


@pytest.mark.django_db(transaction=True)
def test_scope_removed_while_delivery_is_busy_is_checked_again(
    reader, signer, drafted, monkeypatch, mailoutbox
):
    with monkeypatch.context() as patch:
        patch.setattr(outbox, "send_after_commit", lambda ids: None)
        sign(signer, drafted)
    notice = Notice.objects.get()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        assert outbox.attempt(notice.pk) == "busy"
        transaction.set_rollback(True)
    with transaction.atomic():
        grant = PortalAccess.objects.select_for_update().get(user=reader)
        grant.whole_organization = False
        grant.save()
        assert independent(lambda: outbox.attempt(notice.pk)) == "busy"
    notice.refresh_from_db()
    assert notice.attempts == 0
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert not mailoutbox


@pytest.mark.django_db(transaction=True)
def test_recipient_changes_cannot_overtake_mail_in_progress(
    reader, contact, signer, drafted, monkeypatch, mailoutbox
):
    original = EmailMessage.send
    blocked = []

    def during_send(message):
        if message.to == [reader.email]:
            blocked.append(writer_waits(lambda: switch(reader)))
            blocked.append(writer_waits(lambda: close_access([reader.pk])))
        else:
            blocked.append(
                writer_waits(
                    lambda: ClientContact.objects.filter(pk=contact.pk).update(is_active=False)
                )
            )
        return original(message)

    monkeypatch.setattr(EmailMessage, "send", during_send)
    sign(signer, drafted)
    assert addresses(mailoutbox) == sorted([reader.email, contact.email])
    assert blocked == [True, True, True]
    assert switch(reader) is False
