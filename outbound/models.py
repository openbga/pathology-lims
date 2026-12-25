"""Signed report versions on their way to other systems.

An ExportTarget is a folder on the server that an administrator chose, which another system, such as
an interface engine, collects files from. It is retired, never deleted.

An OutboundMessage is one report version for one target, recorded in the transaction that signs the
version (outbound.outbox). It holds ids, a checksum and how delivery stands, never the file or
anything from the report. A settled message (sent, failed or not sent) never changes again: a resend
is a new message that names the one it repeats, who asked for it and why. The database keeps these
rules whatever path makes the change (migration 0002).
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from reports.models import SHA256_PATTERN

NAME_MAX = 120
FOLDER_MAX = 60
FOLDER_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"
REASON_MAX = 1000
NAME_TAKEN = "Another active export target already has this name."
FOLDER_TAKEN = "Another active export target already uses this folder."


class Kind(models.TextChoices):
    """What a message carries. Each kind has its writer in outbound.outbox."""

    REPORT_DATA = "report_data", "Report data file (JSON)"


class Status(models.TextChoices):
    WAITING = "waiting", "Waiting to send"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    NOT_SENT = "not_sent", "Not sent"


class NotSentReason(models.TextChoices):
    TARGET_RETIRED = "target_retired", "The export target is retired"
    DEMONSTRATION = "demonstration", "Demonstration cases are not sent"


class ExportTarget(models.Model):
    name = models.CharField(max_length=NAME_MAX)
    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.REPORT_DATA, editable=False
    )
    # One folder directly under settings.OUTBOUND_ROOT.
    folder = models.CharField(max_length=FOLDER_MAX)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="export_target_active_name",
                violation_error_message=NAME_TAKEN,
            ),
            models.UniqueConstraint(
                fields=["folder"],
                condition=Q(is_active=True),
                name="export_target_active_folder",
                violation_error_message=FOLDER_TAKEN,
            ),
            models.CheckConstraint(
                condition=Q(folder__regex=FOLDER_PATTERN), name="export_target_folder"
            ),
        ]

    def __str__(self):
        return self.name


class OutboundMessage(models.Model):
    target = models.ForeignKey(ExportTarget, on_delete=models.PROTECT, related_name="messages")
    version = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="outbound_messages"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    # Of the file as it was queued. Delivery refuses a file that no longer matches.
    payload_sha256 = models.CharField("File SHA-256", max_length=64)
    queued_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    not_sent_reason = models.CharField(max_length=20, choices=NotSentReason.choices, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    first_attempt_at = models.DateTimeField(null=True)
    last_attempt_at = models.DateTimeField(null=True)
    # The class of the last error only: its message can name a path.
    last_error = models.CharField(max_length=80, blank=True)
    # When it was sent, failed for good or was found not to apply.
    settled_at = models.DateTimeField(null=True)
    resends = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, related_name="resent_as"
    )
    resent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    resend_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        ordering = ["-queued_at", "-pk"]
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(status="waiting"),
                name="outbound_waiting_due",
            ),
            models.Index(fields=["status", "-queued_at"], name="outbound_status_queued"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["target", "version"],
                condition=Q(resends__isnull=True),
                name="outbound_version_once",
            ),
            models.CheckConstraint(
                condition=Q(payload_sha256__regex=SHA256_PATTERN), name="outbound_payload_sha256"
            ),
            models.CheckConstraint(
                condition=Q(status="waiting", settled_at__isnull=True)
                | (~Q(status="waiting") & Q(settled_at__isnull=False)),
                name="outbound_settled_at",
            ),
            models.CheckConstraint(
                condition=Q(status="not_sent") & ~Q(not_sent_reason="")
                | ~Q(status="not_sent") & Q(not_sent_reason=""),
                name="outbound_not_sent_reason",
            ),
            models.CheckConstraint(
                condition=Q(attempts=0, first_attempt_at__isnull=True, last_attempt_at__isnull=True)
                | Q(attempts__gte=1, last_attempt_at__gte=F("first_attempt_at")),
                name="outbound_attempt_times",
            ),
            models.CheckConstraint(
                condition=~Q(status__in=["sent", "failed"]) | Q(attempts__gte=1),
                name="outbound_settled_by_attempt",
            ),
            models.CheckConstraint(
                condition=Q(resends__isnull=True, resent_by__isnull=True, resend_reason="")
                | Q(resends__isnull=False, resent_by__isnull=False, resend_reason__regex=r"\S"),
                name="outbound_resend_whole",
            ),
        ]

    def __str__(self):
        return f"Outbound message {self.pk}"
