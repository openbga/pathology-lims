"""A signed report version is queued with its signature and written to the target's folder."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import demo
from core.models import AuditEvent, Lab
from jobs.models import JobOutcome
from jobs.outbox import MAX_ATTEMPTS, RETRY_DELAYS
from jobs.runner import run
from outbound import outbox, services
from outbound.models import NotSentReason, OutboundMessage, Status
from reports.models import ReportVersion
from reports.selectors import version_data
from reports.tests.conftest import nothing_signed, sign

from .conftest import FOLDER

pytestmark = pytest.mark.django_db


def files(root):
    return sorted(path.name for path in (root / FOLDER).iterdir())


def test_signing_queues_one_message_and_the_job_writes_the_downloaded_file(
    root, signed, viewer_signer
):
    version = ReportVersion.objects.get()
    _facts, expected = version_data(viewer_signer, version.number)
    assert (signed.version, signed.status, signed.attempts) == (version, Status.WAITING, 0)
    assert signed.payload_sha256 == hashlib.sha256(expected).hexdigest()
    assert files(root) == []  # signing writes nothing

    (result,) = run(only=["send_outbound"])

    assert (result.outcome, result.counts) == (JobOutcome.SUCCEEDED, {"messages_sent": 1})
    signed.refresh_from_db()
    assert (signed.status, signed.attempts, signed.last_error) == (Status.SENT, 1, "")
    assert signed.first_attempt_at == signed.last_attempt_at == signed.sent_at
    assert files(root) == [f"{version.number}.json"]
    written = root / FOLDER / f"{version.number}.json"
    assert written.read_bytes() == expected
    assert json.loads(expected)["report"]["number"] == version.number
    assert written.stat().st_mode & 0o777 == 0o640
    assert run(only=["send_outbound"])[0].counts == {}


def test_the_row_audit_event_and_log_hold_no_report_content(signed, identified, caplog, root):
    outbox.deliver_due()
    event = AuditEvent.objects.get(action="outbound_message.sent")
    assert event.after == {
        "target": signed.target_id,
        "folder": FOLDER,
        "version": signed.version.number,
    }
    assert not event.actor.is_active and event.actor.first_name == "Scheduled"
    names = [value for value in (identified.family_name, identified.given_names) if value]
    row = json.dumps(OutboundMessage.objects.values().get(), default=str)
    assert names and not any(name in row or name in caplog.text for name in names)


def test_a_signature_that_is_refused_queues_nothing(renderer, target, drafted, signer, monkeypatch):
    def refuse(version_id):
        real(version_id)
        raise RuntimeError("after the message")

    real = outbox.record_messages
    monkeypatch.setattr(outbox, "record_messages", refuse)
    with pytest.raises(RuntimeError):
        sign(signer, drafted)
    nothing_signed()
    assert not OutboundMessage.objects.exists()


def test_a_retired_target_is_not_queued(renderer, change, drafted, signer):
    change(is_active=False)
    sign(signer, drafted)
    assert not OutboundMessage.objects.exists()


def test_a_missing_folder_is_retried_then_fails(signed, root, caplog):
    (root / FOLDER).rmdir()
    now = timezone.now()
    for number in range(1, MAX_ATTEMPTS + 1):
        outcome, error = outbox.attempt(signed.pk, now=now)
        signed.refresh_from_db()
        assert (signed.attempts, signed.last_error) == (number, "NoFolder")
        assert isinstance(error, outbox.NoFolder)
        if number < MAX_ATTEMPTS:
            assert (outcome, signed.status) == ("retrying", Status.WAITING)
            assert signed.next_attempt_at == now + RETRY_DELAYS[number - 1]
            assert outbox.attempt(signed.pk, now=now) == ("skipped", None)
            now = signed.next_attempt_at
    assert (outcome, signed.status) == ("failed", Status.FAILED)
    assert signed.first_attempt_at < signed.last_attempt_at
    assert not (root / FOLDER).exists()  # never made: an unmounted share is a failure
    assert not AuditEvent.objects.filter(action="outbound_message.sent").exists()
    assert str(root) not in caplog.text


def test_without_a_root_the_message_waits_for_the_next_try(signed, settings):
    settings.OUTBOUND_ROOT = ""
    assert outbox.deliver_due() == {"messages_retrying": 1}
    signed.refresh_from_db()
    assert signed.last_error == "NoFolder"


def test_a_file_cut_short_earlier_is_replaced(signed, root):
    left = root / FOLDER / f".{signed.version.number}.json.part"
    left.write_text("half")
    assert outbox.deliver_due() == {"messages_sent": 1}
    assert files(root) == [f"{signed.version.number}.json"]


def test_a_failed_write_leaves_no_partial_file_and_no_sent_record(signed, root, monkeypatch):
    def full(descriptor):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(outbox.os, "fsync", full)
    assert outbox.deliver_due() == {"messages_retrying": 1}
    signed.refresh_from_db()
    assert (signed.status, signed.last_error, signed.sent_at) == (Status.WAITING, "OSError", None)
    assert files(root) == []
    assert not AuditEvent.objects.filter(action="outbound_message.sent").exists()


def test_a_failing_folder_holds_up_its_own_target_only(
    administrator, renderer, target, root, drafted, signer, monkeypatch
):
    services.create_target(actor=administrator, name="Unmounted", folder="unmounted")
    sign(signer, drafted)
    broken = OutboundMessage.objects.exclude(target=target).get()
    # The next message for the same folder is left alone in this run.
    due = [(broken.pk, broken.target_id), *OutboundMessage.objects.values_list("pk", "target_id")]
    monkeypatch.setattr(outbox, "_due", lambda now: due)
    assert outbox.deliver_due() == {"messages_sent": 1, "messages_retrying": 1, "busy": 1}
    assert OutboundMessage.objects.get(target=target).status == Status.SENT


def test_a_changed_file_fails_at_once(signed, root, monkeypatch):
    monkeypatch.setitem(outbox.BUILDERS, signed.kind, (lambda pk: b"another file", ".json"))
    assert outbox.deliver_due() == {"messages_failed": 1}
    signed.refresh_from_db()
    assert (signed.status, signed.attempts, signed.last_error) == (Status.FAILED, 1, "FileChanged")
    assert files(root) == []


def test_a_target_retired_while_a_message_waits_is_not_sent(signed, change, root):
    change(is_active=False)
    assert outbox.deliver_due() == {"messages_not_sent": 1}
    signed.refresh_from_db()
    assert (signed.status, signed.not_sent_reason) == (
        Status.NOT_SENT,
        NotSentReason.TARGET_RETIRED,
    )
    assert files(root) == []


@pytest.mark.parametrize("case", [True], indirect=True)
def test_a_demonstration_case_leaves_only_the_sealed_demonstration(signed, monkeypatch):
    assert (signed.status, signed.not_sent_reason) == (
        Status.NOT_SENT,
        NotSentReason.DEMONSTRATION,
    )
    assert services.refusal(signed) == services.DEMONSTRATION
    monkeypatch.setattr(demo, "is_sealed", lambda lab: isinstance(lab, Lab))
    assert not outbox.held_back(signed.version_id)


def test_the_database_keeps_a_message_as_queued_and_as_settled(signed, administrator):
    def refused(sql, *params):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    refused("DELETE FROM outbound_outboundmessage")
    refused("DELETE FROM outbound_exporttarget")
    refused("UPDATE outbound_outboundmessage SET payload_sha256 = %s", "0" * 64)
    # A resend of a message still waiting.
    refused(
        "INSERT INTO outbound_outboundmessage (target_id, version_id, kind, payload_sha256, "
        "queued_at, status, not_sent_reason, attempts, next_attempt_at, last_error, resends_id, "
        "resent_by_id, resend_reason) SELECT target_id, version_id, kind, payload_sha256, now(), "
        "'waiting', '', 0, now(), '', id, %s, 'Again' FROM outbound_outboundmessage",
        administrator.pk,
    )
    # A second message for the same target and version.
    with pytest.raises(DatabaseError), transaction.atomic():
        outbox.queue(signed.target, signed.version_id)
    outbox.deliver_due()
    refused("UPDATE outbound_outboundmessage SET status = 'waiting', sent_at = NULL")


def test_a_message_that_is_not_due_is_skipped(signed):
    assert outbox.attempt(signed.pk, now=timezone.now() - timedelta(days=1)) == ("skipped", None)


@pytest.mark.django_db(transaction=True)
def test_a_message_another_run_holds_is_skipped(signed):
    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        OutboundMessage.objects.select_for_update().get(pk=signed.pk)
        assert pool.submit(_elsewhere, signed.pk).result(timeout=30) == ("skipped", None)
    assert outbox.attempt(signed.pk)[0] == "sent"


def _elsewhere(pk):
    try:
        return outbox.attempt(pk)
    finally:
        connection.close()
