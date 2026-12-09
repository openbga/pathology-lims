"""The notification outbox: recording with the change, the first attempt after commit, applying
rules again at sending, retries, failures and what a notice row may hold. The notices are those of
the test topic in conftest.py (a notice to a client's portal account). Synthetic data."""

import json
import logging
import threading
from datetime import timedelta

import pytest
from django.core import mail
from django.core.mail import EmailMessage
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from core.models import Lab
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason

from .conftest import CLOSED, DUMMY, OPENED, PHRASES, TOPIC, raise_notice

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("locmem", "client_topic")]


@pytest.fixture
def capture(django_capture_on_commit_callbacks):
    return django_capture_on_commit_callbacks


@pytest.fixture
def run(capture):
    """Run `fn` in a transaction, then its on-commit callbacks, as a committed change would."""

    def go(fn):
        with capture(execute=True):
            with transaction.atomic():
                return fn()

    return go


@pytest.fixture
def record_only(capture):
    """Run `fn` in a transaction and leave its on-commit callbacks unrun; returns (result,
    callbacks)."""

    def go(fn):
        with capture(execute=False) as callbacks:
            with transaction.atomic():
                result = fn()
        return result, callbacks

    return go


def only_notice():
    return Notice.objects.get()


# Recording and the first attempt ----------------------------------------------------------------


def test_a_change_records_a_waiting_notice_then_sends_it_after_commit(
    record_only, clinic_portal, clinic
):
    _, callbacks = record_only(lambda: raise_notice(clinic_portal, clinic))
    notice = only_notice()
    assert notice.recipient_id == clinic_portal.pk
    assert notice.status == NoticeStatus.WAITING and notice.attempts == 0
    assert notice.reference == clinic.account_number
    assert notice.events == [OPENED] and notice.topic == TOPIC
    assert notice.object_id == clinic.pk
    assert mail.outbox == []
    for callback in callbacks:
        callback()
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.SENT
    assert notice.attempts == 1 and notice.sent_at is not None
    assert notice.last_attempt_at == notice.sent_at
    assert notice.last_error == "" and notice.not_sent_reason == ""
    assert [m.to for m in mail.outbox] == [[clinic_portal.email]]
    assert PHRASES[OPENED] in mail.outbox[0].body


def test_a_rolled_back_change_leaves_no_notice(capture, clinic_portal, clinic):
    class Abort(Exception):
        pass

    with capture(execute=True), pytest.raises(Abort), transaction.atomic():
        raise_notice(clinic_portal, clinic)
        assert Notice.objects.count() == 1  # recorded in the change's own transaction
        raise Abort
    assert Notice.objects.count() == 0
    assert mail.outbox == []


def test_a_notice_is_recorded_in_the_transaction_of_its_change(transactional_db, clinic_portal):
    assert not connection.in_atomic_block
    with pytest.raises(RuntimeError):
        outbox.record(
            recipient=clinic_portal, topic=TOPIC, object_id=1, reference="R", events=[OPENED]
        )
    assert Notice.objects.count() == 0


def test_a_notice_needs_an_event(clinic_portal):
    with pytest.raises(ValueError), transaction.atomic():
        outbox.record(recipient=clinic_portal, topic=TOPIC, object_id=1, reference="R", events=[])


def test_events_are_kept_once_and_in_order(clinic_portal, clinic):
    with transaction.atomic():
        notice = outbox.record(
            recipient=clinic_portal,
            topic=TOPIC,
            object_id=clinic.pk,
            reference="R",
            events=[OPENED, CLOSED, OPENED],
        )
    assert notice.events == [CLOSED, OPENED]
    assert notice.data == {}


def test_the_notice_names_the_laboratory_and_its_public_address(run, clinic_portal, clinic):
    run(lambda: raise_notice(clinic_portal, clinic))
    assert only_notice().status == NoticeStatus.SENT
    body = mail.outbox[0].body
    assert "Example Reference Laboratory" in body
    assert "https://pathology-lims.example.invalid" in body


# The address links in notices point at, and the laboratory's name ---------------------------


def test_the_public_address_is_the_setting_then_render_then_a_real_host(settings, monkeypatch):
    settings.ALLOWED_HOSTS = ["localhost", "testserver", ".labs.example.invalid"]
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    settings.PUBLIC_URL = "https://configured.example.invalid/"
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://render.example.invalid/")
    assert outbox.base_url() == "https://configured.example.invalid"
    settings.PUBLIC_URL = ""
    assert outbox.base_url() == "https://render.example.invalid"
    monkeypatch.delenv("RENDER_EXTERNAL_URL")
    assert outbox.base_url() == "https://labs.example.invalid"
    settings.ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver", "*"]
    assert outbox.base_url() == "http://localhost:8000"


def test_the_laboratory_name_comes_from_its_profile(lab):
    assert outbox.lab_name() == "Example Reference Laboratory"


def test_the_laboratory_name_has_a_fallback(db):
    Lab.objects.all().delete()
    assert outbox.lab_name() == "The laboratory"


# Email off ---------------------------------------------------------------------------------------


@override_settings(EMAIL_BACKEND=DUMMY)
def test_email_off_marks_the_notice_not_sent_and_it_is_never_retried(
    settings, run, clinic_portal, clinic
):
    run(lambda: raise_notice(clinic_portal, clinic))
    notice = only_notice()
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.MAIL_OFF
    assert notice.sent_at is None and notice.attempts == 0
    assert outbox.deliver_due(now=timezone.now() + timedelta(days=30)) == {
        "sent": 0,
        "retrying": 0,
        "failed": 0,
        "not_sent": 0,
    }
    # Turning email on later does not send what was held back.
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    outbox.deliver_due(now=timezone.now() + timedelta(days=30))
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.NOT_SENT
    assert mail.outbox == []


def test_email_turned_off_after_recording_is_not_sent_either(
    settings, record_only, clinic_portal, clinic
):
    record_only(lambda: raise_notice(clinic_portal, clinic))
    notice = only_notice()
    settings.EMAIL_BACKEND = DUMMY
    assert outbox.send_now([notice.pk]) == {"not_sent": 1}
    notice.refresh_from_db()
    assert (notice.status, notice.not_sent_reason) == (
        NoticeStatus.NOT_SENT,
        NotSentReason.MAIL_OFF,
    )
    assert notice.attempts == 0


# No longer applies at sending --------------------------------------------------------------------


def _deactivate_recipient(ctx):
    User.objects.filter(pk=ctx["portal"].pk).update(is_active=False)


def _recipient_left_email(ctx):
    User.objects.filter(pk=ctx["portal"].pk).update(email="")


def _recipient_moved_organization(ctx):
    User.objects.filter(pk=ctx["portal"].pk).update(client=ctx["other"])


@pytest.mark.parametrize(
    "change",
    [_deactivate_recipient, _recipient_left_email, _recipient_moved_organization],
    ids=["deactivated", "address-removed", "other-organization"],
)
def test_a_notice_that_no_longer_applies_is_not_sent(
    change, record_only, clinic_portal, clinic, other_clinic
):
    record_only(lambda: raise_notice(clinic_portal, clinic))
    notice = only_notice()
    change({"portal": clinic_portal, "other": other_clinic})
    assert outbox.send_now([notice.pk]) == {"not_sent": 1}
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert notice.attempts == 0 and notice.sent_at is None
    assert mail.outbox == []


def test_a_notice_with_no_event_the_handler_knows_is_not_sent(record_only, clinic_portal, clinic):
    record_only(lambda: raise_notice(clinic_portal, clinic, "something_else"))
    notice = only_notice()
    assert outbox.send_now([notice.pk]) == {"not_sent": 1}
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert mail.outbox == []


# Failures and retries ------------------------------------------------------------


@pytest.fixture
def waiting_notice(record_only, clinic_portal, clinic):
    record_only(lambda: raise_notice(clinic_portal, clinic))
    return only_notice()


def fail_sending(monkeypatch, message="mail server down for someone@example.invalid"):
    def broken(self, *args, **kwargs):
        raise ConnectionRefusedError(message)

    monkeypatch.setattr("django.core.mail.EmailMessage.send", broken)


def test_a_failed_send_waits_five_minutes_and_keeps_only_the_error_class(
    monkeypatch, caplog, waiting_notice, clinic
):
    fail_sending(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="pathology_lims.notifications"):
        assert outbox.send_now([waiting_notice.pk]) == {"retrying": 1}
    waiting_notice.refresh_from_db()
    assert waiting_notice.status == NoticeStatus.WAITING
    assert waiting_notice.attempts == 1
    assert waiting_notice.last_error == "ConnectionRefusedError"
    assert waiting_notice.next_attempt_at == waiting_notice.last_attempt_at + timedelta(minutes=5)
    assert waiting_notice.sent_at is None
    assert "Notice not sent" in caplog.text
    assert f"notice={waiting_notice.pk}" in caplog.text
    assert clinic.account_number in caplog.text
    assert "example.invalid" not in caplog.text and "@" not in caplog.text
    assert "mail server down" not in caplog.text


def test_a_backend_that_sends_nothing_counts_as_a_failed_attempt(monkeypatch, waiting_notice):
    monkeypatch.setattr("django.core.mail.EmailMessage.send", lambda self, *a, **kw: 0)
    assert outbox.send_now([waiting_notice.pk]) == {"retrying": 1}
    waiting_notice.refresh_from_db()
    assert waiting_notice.attempts == 1 and waiting_notice.last_error == "NotAccepted"
    assert waiting_notice.status == NoticeStatus.WAITING


def test_deliver_due_waits_for_the_next_time_then_retries(waiting_notice):
    with pytest.MonkeyPatch.context() as failing:
        fail_sending(failing)
        outbox.send_now([waiting_notice.pk])
    waiting_notice.refresh_from_db()
    due = waiting_notice.next_attempt_at
    assert outbox.deliver_due(now=due - timedelta(seconds=1)) == {
        "sent": 0,
        "retrying": 0,
        "failed": 0,
        "not_sent": 0,
    }
    waiting_notice.refresh_from_db()
    assert waiting_notice.attempts == 1 and mail.outbox == []
    assert outbox.deliver_due(now=due)["sent"] == 1
    waiting_notice.refresh_from_db()
    assert waiting_notice.status == NoticeStatus.SENT
    assert waiting_notice.attempts == 2
    assert waiting_notice.last_attempt_at == due and waiting_notice.sent_at == due
    assert waiting_notice.last_error == ""
    assert len(mail.outbox) == 1


def test_retry_delays_follow_the_schedule_and_the_last_failure_is_final(
    monkeypatch, waiting_notice
):
    assert outbox.MAX_ATTEMPTS == len(outbox.RETRY_DELAYS) + 1
    fail_sending(monkeypatch)
    outbox.send_now([waiting_notice.pk])
    for number in range(1, outbox.MAX_ATTEMPTS):
        waiting_notice.refresh_from_db()
        assert waiting_notice.status == NoticeStatus.WAITING
        assert waiting_notice.attempts == number
        assert (
            waiting_notice.next_attempt_at - waiting_notice.last_attempt_at
            == (outbox.RETRY_DELAYS[number - 1])
        )
        result = outbox.deliver_due(now=waiting_notice.next_attempt_at)
        assert result["retrying" if number + 1 < outbox.MAX_ATTEMPTS else "failed"] == 1
    waiting_notice.refresh_from_db()
    assert waiting_notice.status == NoticeStatus.FAILED
    assert waiting_notice.attempts == outbox.MAX_ATTEMPTS
    assert waiting_notice.last_error == "ConnectionRefusedError"
    # A failed notice is left alone.
    far = timezone.now() + timedelta(days=365)
    assert outbox.deliver_due(now=far)["failed"] == 0
    waiting_notice.refresh_from_db()
    assert waiting_notice.attempts == outbox.MAX_ATTEMPTS


def test_a_success_after_some_failures_is_sent(monkeypatch, waiting_notice):
    real_send = EmailMessage.send
    failures = []

    def flaky(self, *args, **kwargs):
        if len(failures) < 2:
            failures.append(1)
            raise TimeoutError("slow server")
        return real_send(self, *args, **kwargs)

    monkeypatch.setattr("django.core.mail.EmailMessage.send", flaky)
    outbox.send_now([waiting_notice.pk])
    for _ in range(2):
        waiting_notice.refresh_from_db()
        outbox.deliver_due(now=waiting_notice.next_attempt_at)
    waiting_notice.refresh_from_db()
    assert waiting_notice.status == NoticeStatus.SENT
    assert waiting_notice.attempts == 3
    assert waiting_notice.last_error == ""
    assert waiting_notice.sent_at is not None
    assert len(mail.outbox) == 1


def test_a_notice_is_attempted_at_most_once_per_call_when_not_waiting(waiting_notice):
    assert outbox.attempt(waiting_notice.pk) == "sent"
    assert outbox.attempt(waiting_notice.pk) == "skipped"
    assert len(mail.outbox) == 1


def test_a_notice_not_yet_due_is_skipped(waiting_notice):
    Notice.objects.filter(pk=waiting_notice.pk).update(
        next_attempt_at=timezone.now() + timedelta(hours=1)
    )
    assert outbox.attempt(waiting_notice.pk) == "skipped"
    assert mail.outbox == []


def test_a_handler_that_raises_counts_a_failed_attempt_and_does_not_raise(
    monkeypatch, caplog, waiting_notice
):
    message = "handler " + "broke for someone@example.invalid"

    def handler(topic):
        def prepare(notice):
            raise RuntimeError(message)

        return prepare

    monkeypatch.setattr("jobs.outbox.notice_handler", handler)
    with caplog.at_level(logging.WARNING, logger="pathology_lims.notifications"):
        result = outbox.send_now([waiting_notice.pk])  # does not raise
    assert result == {"retrying": 1}
    waiting_notice.refresh_from_db()
    assert waiting_notice.status == NoticeStatus.WAITING
    assert waiting_notice.attempts == 1
    assert waiting_notice.last_error == "RuntimeError"
    assert waiting_notice.next_attempt_at == waiting_notice.last_attempt_at + timedelta(minutes=5)
    assert "handler broke" not in caplog.text and "example.invalid" not in caplog.text
    assert mail.outbox == []


# Locking -----------------------------------------------------------------------------------------


@pytest.fixture
def committed_notice(transactional_db, clinic_portal, clinic):
    with transaction.atomic():
        return outbox.record(
            recipient=clinic_portal,
            topic=TOPIC,
            object_id=clinic.pk,
            reference=clinic.account_number,
            events=[OPENED],
        )


def test_a_notice_locked_by_another_transaction_is_skipped(committed_notice):
    locked, release, done = threading.Event(), threading.Event(), threading.Event()

    def holder():
        try:
            with transaction.atomic():
                Notice.objects.select_for_update().get(pk=committed_notice.pk)
                locked.set()
                release.wait(timeout=20)
        finally:
            connection.close()
            done.set()

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert locked.wait(timeout=20)
        assert outbox.attempt(committed_notice.pk) == "skipped"
        assert mail.outbox == []
    finally:
        release.set()
        thread.join(timeout=20)
    assert done.is_set()
    Notice.objects.get(pk=committed_notice.pk, status=NoticeStatus.WAITING, attempts=0)


# What a notice row holds ------------------------------------------------------------


def test_notice_rows_never_hold_record_text(monkeypatch, run, make_user, clinic_portal):
    from clients.models import Client

    sentinel = "SENTINELRECORDTEXTX"
    organization = Client.objects.create(name=f"{sentinel} name", account_number="EXSENT")
    portal = make_user("sentinel_portal", client=organization)
    run(lambda: raise_notice(portal, organization, OPENED))
    run(lambda: raise_notice(portal, organization, CLOSED))
    fail_sending(monkeypatch, message=f"{sentinel} in a server message")
    run(lambda: raise_notice(portal, organization, CLOSED))
    notices = list(Notice.objects.all())
    assert {n.status for n in notices} >= {NoticeStatus.SENT, NoticeStatus.WAITING}
    assert len(notices) == 3
    for notice in notices:
        for name in ("events", "data", "reference", "last_error", "topic", "not_sent_reason"):
            assert sentinel not in json.dumps(getattr(notice, name)), (notice.pk, name)
