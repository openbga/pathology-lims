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
   renamed to `<version number>.json`, so a collector never sees half a file. The folder must exist
   and is never made here. docs/operations.md says how to mount a share so that a lost one is a
   failure and not a folder on the server's own disk.
4. Sent, with an audit event by the scheduled jobs' account (jobs.actor).

An attempt that fails is counted and the next one waits RETRY_DELAYS; after MAX_ATTEMPTS it is
Failed. Once a target's folder is missing, or FOLDER_FAILURES files in a row cannot be written to
it, the run counts the same failure for the rest of that target's due messages without trying the
folder again, so each of them fails for good at its own time. A message's last attempt always tries
it. One file that cannot be written costs the others nothing.

A row, the audit event and the log carry ids, the version's number and the class of an error, never
a name, report text or a path. The row alone keeps the file's checksum, and no page shows it: like a
report's own checksum (reports.selectors), it would let someone who knows a patient confirm a guess.
Delivery is at least once: if the process stops after the file is in place and before its row
is marked sent, the next attempt writes the same file again, under the same name.
"""

import errno
import hashlib
import logging
import os
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection, transaction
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


# This many files in a row that cannot be written: the folder is at fault, not a file.
FOLDER_FAILURES = 3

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
        values |= {
            "status": Status.NOT_SENT,
            "not_sent_reason": NotSentReason.DEMONSTRATION,
            "settled_at": timezone.now(),
        }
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
    # short. Owner and group: the collector reads the file through its group, which the folder
    # gives it when it has the setgid bit (docs/operations.md).
    temporary = folder / f".{name}.part"
    # Opened first: a folder that may not be read is refused before a file is in place.
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        temporary.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(temporary, flags, 0o600), "wb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), 0o640)
            os.fsync(file.fileno())
        os.replace(temporary, folder / name)
        _sync(directory)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    finally:
        os.close(directory)


def _sync(directory):
    """Make the new name last before the message is marked sent, where the file system can."""
    try:
        os.fsync(directory)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise


def _due(now):
    # All of them: a broken target's backlog must not hide another target's messages.
    return list(
        OutboundMessage.objects.filter(status=Status.WAITING, next_attempt_at__lte=now)
        .order_by("next_attempt_at", "pk")
        .values_list("pk", "target_id", "attempts")
    )


def deliver_due(now=None):
    """The `send_outbound` job: an attempt for each waiting message whose time has come, oldest
    first. At most SEND_BATCH of them reach for a folder; the rest wait for the next run."""
    now = now or timezone.now()
    counts = Counter()
    down = {}  # target: what its folder failed with in this run
    in_a_row = Counter()  # target: files that could not be written since the last one that was
    tried = 0
    for pk, target_id, attempts in _due(now):
        if target_id not in down or _is_last(attempts):
            if tried >= SEND_BATCH:
                counts["busy"] += 1
                continue
            tried += 1
        outcome, exc = attempt(pk, now=max(now, timezone.now()), down=down.get(target_id))
        if outcome != "skipped":
            counts[outcome if outcome == "busy" else f"messages_{outcome}"] += 1
        if isinstance(exc, OSError):
            in_a_row[target_id] += 1
        elif outcome == "sent":
            in_a_row[target_id] = 0
        failed = isinstance(exc, NoFolder) or in_a_row[target_id] >= FOLDER_FAILURES
        if failed and target_id not in down:
            down[target_id] = exc
    return dict(counts)


def _is_last(attempts):
    """Whether a message with this many attempts behind it has one left, which always tries."""
    return attempts + 1 >= MAX_ATTEMPTS


def attempt(pk, now=None, down=None):
    """Try to deliver message `pk` once. Returns (outcome, error): "sent", "retrying", "failed",
    "not_sent", "busy" (a row it needs is being changed; tried again soon, uncounted) or "skipped"
    (locked, settled or not due), and the exception behind a failure. `down` is what the target's
    folder failed with just now: the attempt fails the same way without trying it, unless it is the
    message's last."""
    try:
        return _attempt(pk, now or timezone.now(), down)
    except DatabaseError as exc:
        if is_lock_unavailable(exc):  # such as a reset of the demonstration
            return "busy", exc
        raise


@transaction.atomic
def _attempt(pk, now, down):
    _reserve()
    message = (
        OutboundMessage.objects.select_for_update(skip_locked=True)
        .filter(pk=pk, status=Status.WAITING, next_attempt_at__lte=now)
        .first()
    )
    if message is None:
        return "skipped", None
    try:
        with transaction.atomic():
            return _deliver(message, now, down), None
    except Exception as exc:  # rolled back to the savepoint; the message is still held
        message.refresh_from_db()
        if is_lock_unavailable(exc):
            message.next_attempt_at = now + BUSY_DELAY
            message.save(update_fields=["next_attempt_at"])
            return "busy", exc
        return _failed(message, exc, now), exc


def _reserve():
    """Bound the lock waits and take the table's write lock first, as jobs.outbox does: a
    whole-database lock (core.demo.lock_application_tables) then waits for the attempt instead of
    the two waiting on each other over this table."""
    table = connection.ops.quote_name(OutboundMessage._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT}'")
        cursor.execute(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE")


@sensitive_variables("data")
def _deliver(message, now, down):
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
        message.status, message.not_sent_reason, message.settled_at = Status.NOT_SENT, reason, now
        message.save(update_fields=["status", "not_sent_reason", "settled_at"])
        return "not_sent"
    if down is not None and not _is_last(message.attempts):
        raise down.with_traceback(None)
    data, checksum = _payload(message.kind, message.version_id)
    if checksum != message.payload_sha256:
        raise FileChanged
    number = ReportVersion.objects.values_list("number", flat=True).get(pk=message.version_id)
    message.status, message.settled_at, message.last_error = Status.SENT, now, ""
    _count(message, now, "status", "settled_at")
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
    final = isinstance(exc, FINAL_ERRORS) or _is_last(message.attempts)
    if final:
        message.status, message.settled_at = Status.FAILED, now
    else:
        message.next_attempt_at = now + RETRY_DELAYS[message.attempts]
    _count(message, now, "status", "next_attempt_at", "settled_at")
    logger.warning(
        "Outbound message not sent: message=%s target=%s attempt=%s error=%s %s",
        message.pk,
        message.target_id,
        message.attempts,
        message.last_error,
        "final" if final else f"retry_at={message.next_attempt_at.isoformat()}",
    )
    return "failed" if final else "retrying"
