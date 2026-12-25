"""The outbox of signed report versions: recorded with the signature, delivered by the scheduled
job `send_outbound` (`deliver_due`) and retried until they are sent, fail for good or no longer
apply. jobs.outbox does the same for email notices, and this module keeps its retry times.

Recording: reports.services calls `record_messages` inside the signing transaction, after the
version's own writes: one message for each active target. A signature that rolls back leaves none.
Signing writes no file and never waits for a target's folder.

Delivering: each attempt runs in its own transaction with the message locked, so a second run skips
it. It holds the target FOR SHARE, then in order:

1. Target retired, or a demonstration case outside the sealed demonstration: Not sent.
2. Build the file again from the frozen report (reports.selectors.export_data) and compare it with
   the queued checksum. A difference is final: Failed.
3. Write it to the target's folder under settings.OUTBOUND_ROOT: a hidden temporary file first, then
   renamed to `<version number>.json`, so a collector never sees half a file. The folder must exist:
   a share that is not mounted is a failure, not a new folder on the server's own disk.
4. Sent, with an audit event by the scheduled jobs' account (jobs.actor).

An attempt that fails is counted and the next one waits RETRY_DELAYS; after MAX_ATTEMPTS it is
Failed. A run leaves the rest of a target's messages for the next run once its folder fails.

A row, the audit event and the log carry ids, the version's number and the class of an error, never
a name, report text or a path. The row alone keeps the file's checksum, and no page shows it: like a
report's own checksum (reports.selectors), it would let someone who knows a patient confirm a guess.
Delivery is at least once: if the process stops after the file is in place and before its row
is marked sent, the next attempt writes the same file again, under the same name.
"""

import hashlib
import logging
import os
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from cases.models import Case
from core import demo
from core.audit import record_event
from core.models import Lab
from jobs.actor import system_account
from jobs.locks import is_lock_unavailable, share_lock
from jobs.outbox import BUSY_DELAY, LOCK_WAIT, MAX_ATTEMPTS, RETRY_DELAYS, SEND_BATCH
from reports.models import ReportVersion
from reports.selectors import Damaged, export_data

from .models import ExportTarget, Kind, NotSentReason, OutboundMessage, Status

logger = logging.getLogger("pathology_lims.outbound")


class NoFolder(Exception):
    """OUTBOUND_ROOT is not set, or the target's folder is not there."""


class FileChanged(Exception):
    """The file built now is not the one that was queued."""


# Trying again cannot help: the same file would be built.
FINAL_ERRORS = (Damaged, FileChanged)


# Each kind's file for a version's key. The file's extension follows it.
BUILDERS = {Kind.REPORT_DATA: (export_data, ".json")}


@sensitive_variables()
def _payload(kind, version_id):
    data = BUILDERS[kind][0](version_id)
    return data, hashlib.sha256(data).hexdigest()


def held_back(version_id):
    """Whether the version is of a demonstration case and this is not the sealed demonstration,
    where every record is invented."""
    if not Case.objects.filter(report__versions=version_id, is_demonstration=True).exists():
        return False
    lab = Lab.objects.filter(pk=1).first()
    return lab is None or not demo.is_sealed(lab)


def queue(target, version_id, **values):
    """Record the message that takes the version to `target`, in the caller's transaction."""
    if not connection.in_atomic_block:
        raise RuntimeError("Queue a message in the transaction of the change that raises it.")
    if held_back(version_id):
        values |= {"status": Status.NOT_SENT, "not_sent_reason": NotSentReason.DEMONSTRATION}
    return OutboundMessage.objects.create(
        target=target,
        version_id=version_id,
        kind=target.kind,
        payload_sha256=_payload(target.kind, version_id)[1],
        **values,
    )


def record_messages(version_id):
    """Called in every signature, after its writes."""
    for target in ExportTarget.objects.filter(is_active=True).order_by("pk"):
        queue(target, version_id)


def folder_of(target):
    """The target's folder, or None while OUTBOUND_ROOT is not set or the folder is missing."""
    if not settings.OUTBOUND_ROOT:
        return None
    folder = Path(settings.OUTBOUND_ROOT) / target.folder
    return folder if folder.is_dir() else None


@sensitive_variables("data")
def _write(target, name, data):
    folder = folder_of(target)
    if folder is None:
        raise NoFolder
    # One temporary name for each report, so the next attempt clears up after one that was cut
    # short. Owner and group: the collector reads the file through the folder's group.
    temporary = folder / f".{name}.part"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        with os.fdopen(os.open(temporary, flags, 0o600), "wb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), 0o640)
            os.fsync(file.fileno())
        os.replace(temporary, folder / name)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _due(now):
    # All of them: a broken target's backlog must not hide another target's messages.
    return list(
        OutboundMessage.objects.filter(status=Status.WAITING, next_attempt_at__lte=now)
        .order_by("next_attempt_at", "pk")
        .values_list("pk", "target_id")
    )


def deliver_due(now=None):
    """The `send_outbound` job: an attempt for each waiting message whose time has come, oldest
    first, at most SEND_BATCH of them."""
    now = now or timezone.now()
    counts = Counter()
    unreachable = set()
    tried = 0
    for pk, target_id in _due(now):
        if target_id in unreachable or tried >= SEND_BATCH:
            counts["busy"] += 1
            continue
        tried += 1
        outcome, exc = attempt(pk, now=max(now, timezone.now()))
        if outcome != "skipped":
            counts[outcome if outcome == "busy" else f"messages_{outcome}"] += 1
        if isinstance(exc, (NoFolder, OSError)):
            unreachable.add(target_id)
    return dict(counts)


def attempt(pk, now=None):
    """Try to deliver message `pk` once. Returns (outcome, error): "sent", "retrying", "failed",
    "not_sent", "busy" (a row it needs is being changed; tried again a minute later, uncounted) or
    "skipped" (locked, settled or not due), and the exception behind a failure."""
    now = now or timezone.now()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT}'")
        message = (
            OutboundMessage.objects.select_for_update(skip_locked=True)
            .filter(pk=pk, status=Status.WAITING, next_attempt_at__lte=now)
            .first()
        )
        if message is None:
            return "skipped", None
        try:
            with transaction.atomic():
                return _deliver(message, now), None
        except Exception as exc:  # rolled back to the savepoint; the message is still held
            message.refresh_from_db()
            if is_lock_unavailable(exc):
                message.next_attempt_at = now + BUSY_DELAY
                message.save(update_fields=["next_attempt_at"])
                return "busy", exc
            return _failed(message, exc, now), exc


@sensitive_variables("data")
def _deliver(message, now):
    share_lock(ExportTarget, [message.target_id])
    target = ExportTarget.objects.get(pk=message.target_id)
    reason = (
        NotSentReason.TARGET_RETIRED
        if not target.is_active
        else NotSentReason.DEMONSTRATION
        if held_back(message.version_id)
        else None
    )
    if reason:
        message.status, message.not_sent_reason = Status.NOT_SENT, reason
        message.save(update_fields=["status", "not_sent_reason"])
        return "not_sent"
    data, checksum = _payload(message.kind, message.version_id)
    if checksum != message.payload_sha256:
        raise FileChanged
    number = ReportVersion.objects.values_list("number", flat=True).get(pk=message.version_id)
    message.status, message.sent_at, message.last_error = Status.SENT, now, ""
    _count(message, now, "status", "sent_at")
    record_event(
        actor=system_account(),
        action="outbound_message.sent",
        obj=message,
        after={"target": target.pk, "folder": target.folder, "version": number},
    )
    # Last: whatever the database refuses above is refused before the file leaves.
    _write(target, f"{number}{BUILDERS[message.kind][1]}", data)
    return "sent"


def _count(message, now, *fields):
    message.attempts += 1
    message.first_attempt_at = message.first_attempt_at or now
    message.last_attempt_at = max(now, message.first_attempt_at)
    message.save(
        update_fields=["attempts", "first_attempt_at", "last_attempt_at", "last_error", *fields]
    )


def _failed(message, exc, now):
    message.last_error = type(exc).__name__[:80]
    final = isinstance(exc, FINAL_ERRORS) or message.attempts + 1 >= MAX_ATTEMPTS
    if final:
        message.status = Status.FAILED
    else:
        message.next_attempt_at = now + RETRY_DELAYS[message.attempts]
    _count(message, now, "status", "next_attempt_at")
    logger.warning(
        "Outbound message not sent: message=%s target=%s attempt=%s error=%s %s",
        message.pk,
        message.target_id,
        message.attempts,
        message.last_error,
        "final" if final else f"retry_at={message.next_attempt_at.isoformat()}",
    )
    return "failed" if final else "retrying"
