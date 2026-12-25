"""Reads of the export targets and the outbound messages, for administrators. They show a version's
number and how delivery stands, never report content or the file's checksum (outbound.outbox)."""

from django.db.models import Count, Q

from .models import ExportTarget, OutboundMessage, Status
from .outbox import folder_of
from .permissions import require_keeper

FAILED = Q(status=Status.FAILED, resent_as__isnull=True)
# The list's Status filter. A failed message that was resent is settled by the message after it.
STATUSES = {
    "waiting": ("Waiting to send", Q(status=Status.WAITING)),
    "failed": ("Failed", FAILED),
    "sent": ("Sent", Q(status=Status.SENT)),
    "not_sent": ("Not sent", Q(status=Status.NOT_SENT)),
    "failed_resent": (
        "Failed, then resent",
        Q(status=Status.FAILED, resent_as__isnull=False),
    ),
}
TONES = {
    Status.WAITING: "progress",
    Status.SENT: "success",
    Status.FAILED: "danger",
    Status.NOT_SENT: "neutral",
}
# What an error class means to the person who can act on it.
ERRORS = {
    "NoFolder": "The target's folder was not found on the server.",
    "OSError": "The server could not write the file, for example because the disk is full.",
    "PermissionError": "The server may not write to the target's folder.",
    "FileChanged": "The file is no longer the one that was queued, for example after a software "
    "update. Resend the message to queue the current file.",
    "Damaged": "The stored report does not match its checksum. Tell whoever runs the server.",
}
OTHER_ERROR = "The file could not be sent. Whoever runs the server can find the error in its log."


def targets(user):
    """Every target, with `waiting` and `failed` (its messages that need attention)."""
    require_keeper(user)
    return ExportTarget.objects.annotate(
        waiting=Count("messages", filter=Q(messages__status=Status.WAITING), distinct=True),
        failed=Count(
            "messages",
            filter=Q(messages__status=Status.FAILED, messages__resent_as__isnull=True),
            distinct=True,
        ),
    )


def with_folders(rows):
    """Each target with `found`: whether the server has its folder now."""
    rows = list(rows)
    for target in rows:
        target.found = folder_of(target) is not None
    return rows


def messages_of(user):
    """The messages, with their version but not its report: only the number is shown."""
    require_keeper(user)
    return OutboundMessage.objects.select_related(
        "target", "version", "resent_as", "resends", "resent_by"
    ).defer("version__content", "version__content_sha256")


def with_labels(rows):
    """Each message with its `tone` and what its last error means (`problem`)."""
    rows = list(rows)
    for message in rows:
        message.tone = TONES[message.status]
        message.problem = ERRORS.get(message.last_error, OTHER_ERROR) if message.last_error else ""
    return rows


def chain(message):
    """The message and every one it repeats or that repeats it, oldest first."""
    related = OutboundMessage.objects.filter(
        target_id=message.target_id, version_id=message.version_id
    ).select_related("resent_by")
    return with_labels(related.order_by("pk"))
