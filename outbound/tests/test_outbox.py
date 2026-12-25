"""A signed report version is queued with its signature and written to the target's folder."""

import errno
import hashlib
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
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
    assert signed.first_attempt_at == signed.last_attempt_at == signed.settled_at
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
    assert (signed.status, signed.last_error, signed.settled_at) == (
        Status.WAITING,
        "OSError",
        None,
    )
    assert files(root) == []
    assert not AuditEvent.objects.filter(action="outbound_message.sent").exists()


def test_a_failing_folder_holds_up_its_own_target_only(
    administrator, renderer, target, root, drafted, signer, monkeypatch
):
    services.create_target(actor=administrator, name="Unmounted", folder="unmounted")
    sign(signer, drafted)
    broken = OutboundMessage.objects.exclude(target=target).get()
    assert outbox.deliver_due() == {"messages_sent": 1, "messages_retrying": 1}
    assert OutboundMessage.objects.get(target=target).status == Status.SENT
    broken.refresh_from_db()
    assert (broken.status, broken.attempts) == (Status.WAITING, 1)


def test_every_due_message_of_a_failed_folder_counts_the_failure_without_trying_it(
    administrator, renderer, target, root, drafted, signer, monkeypatch
):
    """Three messages for one missing folder: one try of the folder, one attempt each, so none
    waits behind the others to fail for good."""
    others = [
        services.create_target(actor=administrator, name=name, folder=name) for name in ("a", "b")
    ]
    sign(signer, drafted)
    (root / FOLDER).rmdir()
    monkeypatch.setattr(
        outbox, "_due", lambda now: [(m.pk, target.pk, 0) for m in OutboundMessage.objects.all()]
    )
    tried = []
    real = outbox.folder_of
    monkeypatch.setattr(outbox, "folder_of", lambda found: tried.append(found) or real(found))
    monkeypatch.setattr(outbox, "SEND_BATCH", 1)
    assert outbox.deliver_due() == {"messages_retrying": 1 + len(others)}
    assert len(tried) == 1
    assert set(OutboundMessage.objects.values_list("attempts", "last_error")) == {(1, "NoFolder")}


@pytest.mark.parametrize(
    ("blocked", "counts"),
    [
        (1, {"messages_retrying": 1, "messages_sent": 1}),
        (outbox.FOLDER_FAILURES, {"messages_retrying": outbox.FOLDER_FAILURES + 1}),
    ],
)
def test_one_file_that_cannot_be_written_costs_the_others_nothing(
    administrator, renderer, target, root, drafted, signer, monkeypatch, blocked, counts
):
    """Several files in a row that cannot be written are the folder's failure, one is not."""
    for name in [f"blocked-{number}" for number in range(blocked)]:
        services.create_target(actor=administrator, name=name, folder=name)
    sign(signer, drafted)
    good = OutboundMessage.objects.get(target=target)
    for message in OutboundMessage.objects.exclude(pk=good.pk):
        # A folder stands where the file should go.
        (root / message.target.folder / f"{good.version.number}.json").mkdir(parents=True)
    # As if all were for one target, the good one last.
    due = [(m.pk, target.pk, 0) for m in OutboundMessage.objects.exclude(pk=good.pk)]
    monkeypatch.setattr(outbox, "_due", lambda now: [*due, (good.pk, target.pk, 0)])
    assert outbox.deliver_due() == counts
    assert (files(root) == []) is (blocked > 1)


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every folder")
def test_a_folder_that_may_not_be_read_is_refused_before_a_file_is_in_place(signed, root):
    (root / FOLDER).chmod(0o300)
    try:
        assert outbox.deliver_due() == {"messages_retrying": 1}
    finally:
        (root / FOLDER).chmod(0o700)
    signed.refresh_from_db()
    assert signed.last_error == "PermissionError"
    assert files(root) == []


def test_a_file_system_that_cannot_sync_a_folder_still_takes_the_file(signed, root, monkeypatch):
    real = os.fsync

    def files_only(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "Invalid argument")
        real(descriptor)

    monkeypatch.setattr(outbox.os, "fsync", files_only)
    assert outbox.deliver_due() == {"messages_sent": 1}
    assert files(root) == [f"{signed.version.number}.json"]


def test_the_last_attempt_always_tries_the_folder(signed, root):
    """A message whose attempts were all counted for the folder still gets one try of its own."""
    down = PermissionError(13, "Permission denied")
    now = timezone.now()
    for _ in range(MAX_ATTEMPTS - 1):
        assert outbox.attempt(signed.pk, now=now, down=down) == ("retrying", down)
        signed.refresh_from_db()
        now = signed.next_attempt_at
    assert files(root) == []
    assert outbox.attempt(signed.pk, now=now, down=down) == ("sent", None)


def test_a_busy_message_does_not_replace_what_the_folder_failed_with(monkeypatch):
    broken, busy = PermissionError(13, "Permission denied"), DatabaseError("locked")
    results = [("retrying", broken)] * outbox.FOLDER_FAILURES + [("busy", busy)]
    passed = []

    def attempt(pk, now, down):
        passed.append(down)
        return results[pk] if pk < len(results) else ("retrying", down)

    monkeypatch.setattr(outbox, "attempt", attempt)
    monkeypatch.setattr(outbox, "_due", lambda now: [(pk, 1, 0) for pk in range(len(results) + 1)])
    outbox.deliver_due()
    assert passed == [None] * outbox.FOLDER_FAILURES + [broken, broken]


def test_a_run_reaches_for_a_folder_a_limited_number_of_times(
    administrator, renderer, target, root, drafted, signer, monkeypatch
):
    (root / "second").mkdir()
    services.create_target(actor=administrator, name="Second", folder="second")
    sign(signer, drafted)
    monkeypatch.setattr(outbox, "SEND_BATCH", 1)
    assert outbox.deliver_due() == {"messages_sent": 1, "busy": 1}
    assert outbox.deliver_due() == {"messages_sent": 1}


def test_last_attempts_on_a_failed_folder_count_toward_the_limit(monkeypatch):
    broken, last = PermissionError(13, "Permission denied"), MAX_ATTEMPTS - 1
    tried = []

    def attempt(pk, now, down):
        tried.append(pk)
        return "retrying", broken

    limit = outbox.FOLDER_FAILURES + 1
    due = [(pk, 1, last) for pk in range(limit + 2)] + [(99, 1, 0)]
    monkeypatch.setattr(outbox, "SEND_BATCH", limit)
    monkeypatch.setattr(outbox, "attempt", attempt)
    monkeypatch.setattr(outbox, "_due", lambda now: due)
    assert outbox.deliver_due() == {"messages_retrying": limit + 1, "busy": 2}
    # The first ones reach for the folder; the one that only counts the failure needs no place.
    assert tried == [*range(limit), 99]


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
    assert signed.settled_at > signed.queued_at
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
    refused("UPDATE outbound_outboundmessage SET status = 'waiting', settled_at = NULL")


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


def _in_parallel(pool, work, *args):
    def run():
        try:
            return work(*args)
        finally:
            connection.close()

    return pool.submit(run)


@pytest.mark.django_db(transaction=True)
def test_a_delivery_waits_for_a_reset_and_leaves_the_message_as_it_was(signed):
    """A whole-database lock (core.demo) makes the attempt give up; it does not fail the job."""
    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        demo.lock_application_tables()
        outcome, _error = _in_parallel(pool, outbox.attempt, signed.pk).result(timeout=60)
    assert outcome == "busy"
    signed.refresh_from_db()
    assert (signed.status, signed.attempts) == (Status.WAITING, 0)
    assert outbox.attempt(signed.pk)[0] == "sent"


@pytest.mark.django_db(transaction=True)
def test_two_resends_at_once_queue_one(signed, administrator):
    outbox.deliver_due()

    def again():
        try:
            return services.resend(actor=administrator, message_id=signed.pk, reason="Lost").pk
        except ValidationError as exc:
            return exc.messages

    with ThreadPoolExecutor(2) as pool:
        results = [_in_parallel(pool, again) for _ in range(2)]
        results = [result.result(timeout=60) for result in results]
    assert [services.ALREADY_RESENT] in results
    assert OutboundMessage.objects.filter(resends=signed).count() == 1


def test_the_rules_are_not_unapplied_while_a_message_is_recorded(signed):
    migration = import_module("outbound.migrations.0002_database_rules")
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(migration.REVERSE)
