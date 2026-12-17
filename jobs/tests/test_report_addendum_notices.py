"""Addenda and amendments use the same version outbox and minimum notice content."""

from datetime import timedelta

import pytest
from django.core.mail import EmailMessage
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import ClientContact, ClientSite, ClinicianAffiliation, PortalAccess
from core import demo
from core.audit import record_event
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.registry import REPORT_READY, REPORT_READY_EVENT
from jobs.tests.conftest import locmem as locmem
from reports.delivery import withdraw_copy
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - use the real sign-out workflow
from reports.tests.conftest import IDENTIFIER_VALUE, sign
from reports.tests.test_copy_notices import account, desk, reader
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_report_notices import switch

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf", "locmem")]


def test_each_version_gets_one_notice_per_mailbox_and_only_its_type_and_case_are_named(
    drafted,
    signer,
    lab,
    identified,
    clinic,
    link,
    accessioner,
    settings,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    ordered = reader(clinic, "synthetic-order-reader")
    desk(link.client, ordered.email.upper(), link.site)
    add(accessioner, drafted, link)

    with django_capture_on_commit_callbacks(execute=True) as pending:
        original = sign(signer, drafted)
        second = addendum(
            signer,
            drafted,
            original,
            text="ZzAddendumNarrative.",
            results="ZzFurtherWorkResults.",
        )
        third = addendum(signer, drafted, second)
        corrected = amendment(signer, drafted, second, reason="ZzAmendmentReason.")
        assert not mailoutbox
    assert len(pending) == 4
    notices = list(Notice.objects.filter(topic=REPORT_READY).order_by("pk"))
    versions = (original, second, third, corrected)
    assert [notice.object_id for notice in notices] == [version.pk for version in versions]
    assert len(mailoutbox) == 4 and len({notice.mailbox_marker for notice in notices}) == 4

    portal = settings.PUBLIC_URL + reverse("portal:home")
    wording = (
        ("Report ready", "A report is ready"),
        ("Addendum ready", "An addendum is ready"),
        ("Addendum ready", "An addendum is ready"),
        ("Report amended", "A report was amended"),
    )
    for message, notice, (subject, lead) in zip(mailoutbox, notices, wording, strict=True):
        assert message.subject == f"{lab.name} — {subject}"
        assert message.body == (
            f"{lead} for case {drafted.number}.\n\nSign in to the portal at {portal}\n"
        )
        assert message.to == [ordered.email]
        assert not message.attachments
        assert notice.status == NoticeStatus.SENT
        assert notice.data == {} and notice.events == [REPORT_READY_EVENT]
        assert notice.reference == drafted.number and notice.contact_id is None
        for private in (
            identified.family_name,
            IDENTIFIER_VALUE,
            *(version.number for version in versions),
            "ZzAddendumNarrative",
            "ZzFurtherWorkResults",
            "ZzAmendmentReason",
            "Updated site",
        ):
            assert private not in message.subject + message.body + str(notice.data)


@pytest.mark.parametrize("issue", (addendum, amendment))
def test_retries_recheck_withdrawals_recipient_scope_and_shared_mailbox_opt_out(
    drafted, signer, clinic, link, accessioner, monkeypatch, caplog, mailoutbox, issue
):
    selection = add(accessioner, drafted, link)
    surviving_site = ClientSite.objects.create(client=link.client, name="Synthetic south site")
    surviving_link = ClinicianAffiliation.objects.create(
        client=link.client, clinician=link.clinician, site=surviving_site
    )
    add(accessioner, drafted, surviving_link)

    ordered = reader(clinic, "ordered")
    withdrawn = reader(link.client, "withdrawn", link.site)
    survivor = reader(link.client, "survivor", link.site, surviving_site)
    ended = reader(link.client, "ended", surviving_site)
    quiet = account(clinic, "quiet")
    quiet_contact = desk(link.client, quiet.email.upper(), surviving_site)
    moved_reader = reader(link.client, "moved-reader", surviving_site)
    moved_contact = desk(clinic, "moved-contact@example.invalid")
    original = sign(signer, drafted)
    version = issue(signer, drafted, original)
    queued = Notice.objects.filter(topic=REPORT_READY, object_id=version.pk)
    assert queued.count() == 7

    def unavailable(message):
        raise ConnectionError(f"refused {message.to}")

    with monkeypatch.context() as patch:
        patch.setattr(EmailMessage, "send", unavailable)
        assert all(outbox.attempt(pk) == "retrying" for pk in queued.values_list("pk", flat=True))
    assert not mailoutbox and "example.invalid" not in caplog.text
    withdraw_copy(**withdrawal(accessioner, selection))
    PortalAccess.objects.filter(user=ended).update(ends_at=timezone.now() - timedelta(days=1))
    switch(quiet)
    # Both destinations participate in this report, but the notice was issued for the
    # original organization. A newly valid grant or the same address cannot transfer it.
    User.objects.filter(pk=moved_reader.pk).update(client=clinic)
    PortalAccess.objects.filter(user=moved_reader, client=clinic).update(whole_organization=True)
    ClientContact.objects.filter(pk=moved_contact.pk).update(client=link.client)

    deferred = timezone.now() + timedelta(hours=1)
    for person in (withdrawn, ended, moved_reader):
        assert outbox.attempt(queued.get(recipient=person).pk, now=deferred) == "not_sent"
    for person in (quiet_contact, moved_contact):
        assert outbox.attempt(queued.get(contact=person).pk, now=deferred) == "not_sent"
    for person in (ordered, survivor):
        assert outbox.attempt(queued.get(recipient=person).pk, now=deferred) == "sent"
    assert set(queued.filter(status=NoticeStatus.SENT).values_list("recipient_id", flat=True)) == {
        ordered.pk,
        survivor.pk,
    }
    assert (
        queued.filter(
            status=NoticeStatus.NOT_SENT,
            not_sent_reason=NotSentReason.NO_LONGER_APPLIES,
            mailbox_marker="",
        ).count()
        == 5
    )
    assert {tuple(message.to) for message in mailoutbox} == {(ordered.email,), (survivor.email,)}
    subject = "Addendum ready" if issue is addendum else "Report amended"
    assert all(subject in message.subject for message in mailoutbox)


@pytest.mark.parametrize("issue", (addendum, amendment))
def test_sealed_demo_suppresses_notices_for_later_issues(
    drafted, signer, clinic, lab, mailoutbox, django_capture_on_commit_callbacks, issue
):
    ordered = reader(clinic, "sealed-demo")
    original = sign(signer, drafted)
    record_event(
        actor=signer, action=demo.SEAL_ACTION, obj=lab, after={"seal": demo.seal_for(lab, signer)}
    )
    with django_capture_on_commit_callbacks(execute=True):
        version = issue(signer, drafted, original)
    notice = Notice.objects.get(topic=REPORT_READY, object_id=version.pk, recipient=ordered)
    assert (notice.status, notice.not_sent_reason, notice.attempts) == (
        NoticeStatus.NOT_SENT,
        NotSentReason.MAIL_OFF,
        0,
    )
    assert outbox.attempt(notice.pk) == "skipped"
    assert not mailoutbox
