"""A signed version reaches only the current readers and Results contacts of its portal routes."""

from datetime import timedelta

import pytest
from django.core.mail import EmailMessage
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import (
    Client,
    ClientContact,
    ClientSite,
    ClinicianAffiliation,
    PortalAccess,
    Responsibility,
)
from core import demo
from core.audit import record_event
from jobs import outbox, report_notices
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.registry import REPORT_READY, REPORT_READY_EVENT
from jobs.tests.conftest import locmem  # noqa: F401 - in-memory mail only
from jobs.tests.test_outbox_follow_ups import independent, writer_waits
from reports.delivery import withdraw_copy
from reports.models import ReportDestination
from reports.tests.conftest import nothing_signed, sign
from reports.tests.test_delivery import add, affiliation, withdrawal
from reports.tests.test_report_notices import addresses, switch

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer", "locmem")]


@pytest.fixture
def link(other_clinic, clinician):
    site = ClientSite.objects.create(client=other_clinic, name="Example Annex")
    return ClinicianAffiliation.objects.create(client=other_clinic, site=site, clinician=clinician)


def account(client, name):
    return User.objects.create_user(name, f"{name}@example.invalid", client=client)


def reader(client, name, *sites):
    user = account(client, name)
    grant = PortalAccess.objects.create(user=user, client=client, whole_organization=not sites)
    grant.sites.add(*sites)
    return user


def desk(client, email, *sites):
    contact = ClientContact.objects.create(
        client=client, name="Synthetic desk", email=email, responsibilities=[Responsibility.RESULTS]
    )
    contact.sites.add(*sites)
    return contact


def test_signed_portal_pairs_reach_only_exact_sites_and_whole_organization(
    accessioner, signer, drafted, clinic, link, lab, mailoutbox, django_capture_on_commit_callbacks
):
    copied = link.client
    second = ClientSite.objects.create(client=copied, name="Second office")
    third = ClientSite.objects.create(client=copied, name="Another office")
    manual = Client.objects.create(name="Example Paper Clinic", account_number="PAPER")
    link.clinician.email = "clinician@example.invalid"
    link.clinician.save(update_fields=["email"])
    add(accessioner, drafted, link)
    for client, site, method in (
        (copied, second, "portal"),
        (copied, third, "fax"),
        (manual, None, "print"),
    ):
        choice = ClinicianAffiliation.objects.create(
            clinician=link.clinician, client=client, site=site
        )
        add(accessioner, drafted, choice, method)

    accounts = [
        reader(clinic, "ordering"),
        reader(copied, "whole"),
        reader(copied, "first", link.site),
        reader(copied, "second", second),
        reader(copied, "both", link.site, second),
    ]
    contacts = [
        desk(clinic, "ordering-desk@example.invalid"),
        desk(copied, "everyone@example.invalid"),
        desk(copied, "site@example.invalid", link.site),
        desk(copied, "also@example.invalid", second),
        desk(copied, "both-sites@example.invalid", link.site, second),
    ]
    reader(manual, "print")
    desk(manual, "print-desk@example.invalid")
    reader(copied, "wrong", third)
    desk(copied, "fax-desk@example.invalid", third)
    account(copied, "no-grant")
    expired = reader(copied, "expired", link.site)
    PortalAccess.objects.filter(user=expired).update(ends_at=timezone.now() - timedelta(days=1))
    wrong = reader(copied, "wrong-grant")
    PortalAccess.objects.filter(user=wrong).update(client=clinic)
    billing = desk(copied, "billing@example.invalid")
    ClientContact.objects.filter(pk=billing.pk).update(responsibilities=["billing"])

    with django_capture_on_commit_callbacks(execute=True):
        version = sign(signer, drafted)
        notices = list(Notice.objects.all())
        assert not mailoutbox
        assert all(n.status == NoticeStatus.WAITING for n in notices)
        assert {(n.report_client_id, n.recipient_id, n.contact_id) for n in notices} == {
            *((u.client_id, u.pk, None) for u in accounts),
            *((c.client_id, None, c.pk) for c in contacts),
        }
        for notice in notices:
            assert notice.topic == REPORT_READY and notice.object_id == version.pk
            assert notice.events == [REPORT_READY_EVENT] and notice.data == {}
            assert notice.reference == drafted.number
    assert addresses(mailoutbox) == sorted(p.email for p in accounts + contacts)
    for message in mailoutbox:
        assert (
            len(message.to) == 1 and not message.cc and not message.bcc and not message.attachments
        )
        assert message.subject == f"{lab.name} — Report ready"
        assert message.body == (
            f"A report is ready for case {drafted.number}.\n\n"
            f"Sign in to the portal at https://pathology-lims.example.invalid{reverse('portal:home')}\n"
        )


def test_site_less_copy_requires_whole_access_and_uses_the_frozen_destination(
    accessioner, supervisor, signer, drafted, link, mailoutbox
):
    whole = ClinicianAffiliation.objects.create(client=link.client, clinician=link.clinician)
    add(accessioner, drafted, whole)
    add(accessioner, drafted, link, "print")
    eligible = reader(link.client, "whole")
    contact = desk(link.client, "central@example.invalid")
    reader(link.client, "site", link.site)
    desk(link.client, "local@example.invalid", link.site)
    sign(signer, drafted)
    affiliation(supervisor, whole, False)
    assert outbox.deliver_due()["sent"] == 2
    assert addresses(mailoutbox) == sorted([eligible.email, contact.email])


def test_one_mailbox_prefers_a_reader_and_honors_only_active_participating_opt_outs(
    accessioner, signer, drafted, link, clinic, mailoutbox
):
    selected = add(accessioner, drafted, link)
    copied = reader(link.client, "shared", link.site)
    desk(clinic, f" \t{copied.email.upper()} ")
    off = account(clinic, "off")
    switch(off)
    desk(link.client, off.email.upper(), link.site)
    outsider = account(Client.objects.create(name="Other example", account_number="EXT"), "other")
    switch(outsider)
    unrelated = desk(clinic, outsider.email)
    inactive = account(link.client, "inactive")
    switch(inactive)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    allowed = desk(clinic, inactive.email)

    sign(signer, drafted)
    assert set(Notice.objects.values_list("recipient_id", "contact_id")) == {
        (copied.pk, None),
        (None, unrelated.pk),
        (None, allowed.pk),
    }
    # A withdrawal cannot hand the queued account's notice to the ordering contact.
    withdraw_copy(**withdrawal(accessioner, selected))
    assert outbox.deliver_due()["not_sent"] == 1
    assert addresses(mailoutbox) == sorted([unrelated.email, allowed.email])


def test_account_opt_out_beats_other_readers_but_an_unselected_affiliation_has_no_effect(
    accessioner, signer, drafted, link, clinic, mailoutbox
):
    other = Client.objects.create(
        name="Example Branch", parent=link.client, account_number="BRANCH"
    )
    ClinicianAffiliation.objects.create(client=other, clinician=link.clinician)
    reader(other, "unselected")
    desk(other, "branch@example.invalid")
    switch(account(other, "outside"))
    allowed = reader(clinic, "OUTSIDE")
    add(accessioner, drafted, link)
    # The account rows are distinct, but the mailbox comparison ignores case.
    switch(account(link.client, "quiet"))
    reader(clinic, "QUIET")
    later = account(clinic, "delayed")
    copied = reader(link.client, "DELAYED", link.site)
    sign(signer, drafted)
    assert set(Notice.objects.values_list("recipient_id", flat=True)) == {allowed.pk, copied.pk}
    switch(later)
    assert outbox.deliver_due()["not_sent"] == 1
    assert addresses(mailoutbox) == [allowed.email]


def test_same_organization_copy_adds_a_site_but_legacy_rows_use_only_the_ordering_route(
    accessioner, signer, drafted, link, clinic, clinic_site, mailoutbox
):
    assert drafted.site_id is None
    local = ClinicianAffiliation.objects.create(
        client=clinic, clinician=link.clinician, site=clinic_site
    )
    add(accessioner, drafted, local)
    add(accessioner, drafted, link)
    ordered = reader(clinic, "whole")
    reader(clinic, "local", clinic_site)
    desk(link.client, "copy@example.invalid")
    sign(signer, drafted)
    assert Notice.objects.count() == 3
    Notice.objects.update(report_client=None)
    assert outbox.deliver_due()["not_sent"] == 2
    assert addresses(mailoutbox) == [ordered.email]


def test_recipient_moved_between_participating_organizations_cannot_inherit_mail(
    accessioner, signer, drafted, link, clinic, mailoutbox
):
    add(accessioner, drafted, link)
    copied = reader(link.client, "moving")
    ordered = desk(clinic, "moving-desk@example.invalid")
    sign(signer, drafted)
    User.objects.filter(pk=copied.pk).update(client=clinic)
    PortalAccess.objects.filter(user=copied, client=clinic).update(whole_organization=True)
    ClientContact.objects.filter(pk=ordered.pk).update(client=link.client)
    assert outbox.deliver_due()["not_sent"] == 2
    assert not mailoutbox


def test_withdrawal_removes_a_site_while_other_routes_at_the_same_organization_survive(
    accessioner, signer, drafted, link, mailoutbox
):
    selected = add(accessioner, drafted, link)
    add(accessioner, drafted, link, "fax")
    other = ClientSite.objects.create(client=link.client, name="Second office")
    second = ClinicianAffiliation.objects.create(
        client=link.client, clinician=link.clinician, site=other
    )
    add(accessioner, drafted, second)
    both = reader(link.client, "both", link.site, other)
    reader(link.client, "single", link.site)
    desk(link.client, "removed@example.invalid", link.site)
    surviving = desk(link.client, "surviving@example.invalid", other)
    sign(signer, drafted)
    withdraw_copy(**withdrawal(accessioner, selected))
    assert outbox.deliver_due()["not_sent"] == 2
    assert addresses(mailoutbox) == sorted([both.email, surviving.email])


def test_retry_rechecks_site_contact_grant_and_cross_organization_opt_out(
    accessioner, signer, drafted, link, clinic, mailoutbox, monkeypatch, caplog
):
    add(accessioner, drafted, link)
    reader(link.client, "site", link.site)
    desk(link.client, "local@example.invalid", link.site)
    ended = reader(link.client, "ended")
    lost = desk(link.client, "no-longer@example.invalid")
    off = account(link.client, "quiet")
    desk(clinic, off.email.upper())
    sign(signer, drafted)

    def unavailable(message):
        raise ConnectionError(f"refused {message.to}")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMessage, "send", unavailable)
        assert outbox.attempt(Notice.objects.get(recipient=ended).pk) == "retrying"
    assert "example.invalid" not in caplog.text
    ClientSite.objects.filter(pk=link.site_id).update(is_active=False)
    PortalAccess.objects.filter(user=ended).update(ends_at=timezone.now() - timedelta(days=1))
    ClientContact.objects.filter(pk=lost.pk).update(responsibilities=[])
    switch(off)
    assert outbox.deliver_due(timezone.now() + timedelta(hours=1))["not_sent"] == 5
    assert not mailoutbox
    assert (
        Notice.objects.filter(
            mailbox_marker="", not_sent_reason=NotSentReason.NO_LONGER_APPLIES
        ).count()
        == 5
    )


def test_cross_organization_addresses_converging_after_signing_keep_one_success_marker(
    accessioner, signer, drafted, link, clinic, mailoutbox, settings
):
    add(accessioner, drafted, link)
    ordered = reader(clinic, "ordered")
    copied = desk(link.client, "copy@example.invalid")
    sign(signer, drafted)
    assert outbox.attempt(Notice.objects.get(recipient=ordered).pk) == "sent"
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = "synthetic-key-for-the-copy-rotation-test"
    ClientContact.objects.filter(pk=copied.pk).update(email=f" {ordered.email.upper()} ")
    assert outbox.attempt(Notice.objects.get(contact=copied).pk) == "not_sent"
    assert addresses(mailoutbox) == [ordered.email]
    assert Notice.objects.exclude(mailbox_marker="").count() == 1


def test_sealed_demo_permanently_suppresses_copy_delivery(
    accessioner, signer, drafted, link, lab, mailoutbox
):
    add(accessioner, drafted, link)
    reader(link.client, "whole")
    desk(link.client, "copy@example.invalid")
    record_event(
        actor=signer, action=demo.SEAL_ACTION, obj=lab, after={"seal": demo.seal_for(lab, signer)}
    )
    sign(signer, drafted)
    assert (
        Notice.objects.filter(
            report_client=link.client,
            status=NoticeStatus.NOT_SENT,
            not_sent_reason=NotSentReason.MAIL_OFF,
        ).count()
        == 2
    )
    assert not outbox.deliver_due()["sent"] and not mailoutbox


def test_failure_after_queuing_rolls_back_destinations_notices_and_signature(
    accessioner, signer, drafted, link, mailoutbox, monkeypatch, django_capture_on_commit_callbacks
):
    add(accessioner, drafted, link)
    reader(link.client, "whole")
    original = outbox.send_after_commit

    def fail(ids):
        original(ids)
        assert Notice.objects.get(pk__in=ids).report_client_id == link.client_id
        assert ReportDestination.objects.exists()
        raise RuntimeError("Synthetic rollback")

    monkeypatch.setattr(outbox, "send_after_commit", fail)
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError, match="Synthetic rollback"),
    ):
        sign(signer, drafted)
    assert nothing_signed() and not ReportDestination.objects.exists()
    assert not Notice.objects.exists() and not mailoutbox


@pytest.fixture
def queued_copy(accessioner, signer, drafted, link, monkeypatch):
    """Commit the signature but leave the first attempt to a separate transaction."""
    selected = add(accessioner, drafted, link)
    desk(link.client, "site-copy@example.invalid", link.site)
    with monkeypatch.context() as patch:
        patch.setattr(outbox, "send_after_commit", lambda ids: None)
        sign(signer, drafted)
    return Notice.objects.get(), withdrawal(accessioner, selected)


@pytest.mark.django_db(transaction=True)
def test_attempt_defers_for_copy_site_mailbox_and_withdrawal_then_reads_committed_scope(
    queued_copy, link, clinic, mailoutbox
):
    notice, removal = queued_copy
    peer = account(clinic, "site-copy")

    def deferred():
        assert independent(lambda: outbox.attempt(notice.pk, now=notice.next_attempt_at)) == "busy"
        notice.refresh_from_db()
        assert notice.status == NoticeStatus.WAITING and notice.attempts == 0

    for row in (link.site, peer, notice.contact, ClientContact.sites.through.objects.get()):
        with transaction.atomic():
            type(row).objects.select_for_update().get(pk=row.pk)
            deferred()
    with transaction.atomic():
        withdraw_copy(**removal)
        deferred()
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mailoutbox


@pytest.mark.django_db(transaction=True)
def test_withdrawal_and_other_organization_opt_out_wait_for_the_send(
    queued_copy, link, clinic, monkeypatch, mailoutbox
):
    notice, removal = queued_copy
    peer = account(clinic, "site-copy")
    blocked = []
    original = EmailMessage.send

    def during_send(message):
        blocked.append(writer_waits(lambda: withdraw_copy(**removal)))
        blocked.append(writer_waits(lambda: switch(peer)))
        blocked.append(
            writer_waits(lambda: ClientSite.objects.filter(pk=link.site_id).update(is_active=False))
        )
        return original(message)

    monkeypatch.setattr(EmailMessage, "send", during_send)
    assert outbox.attempt(notice.pk) == "sent"
    assert blocked == [True, True, True]
    assert addresses(mailoutbox) == [notice.contact.email]
    withdraw_copy(**removal)


@pytest.mark.django_db(transaction=True)
def test_opted_out_mailbox_joining_during_locking_defers_for_a_fresh_read(
    queued_copy, clinic, monkeypatch, mailoutbox
):
    notice, _ = queued_copy
    peer = account(clinic, "another")
    switch(peer)
    original = report_notices._hold_mailbox

    def joining(accounts, contacts):
        held = original(accounts, contacts)
        independent(
            lambda: User.objects.filter(pk=peer.pk).update(email="SITE-COPY@example.invalid")
        )
        return held

    with monkeypatch.context() as patch:
        patch.setattr(report_notices, "_hold_mailbox", joining)
        assert outbox.attempt(notice.pk) == "busy"
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.WAITING and notice.attempts == 0
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mailoutbox
