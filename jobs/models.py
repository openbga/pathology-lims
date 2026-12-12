"""Scheduled jobs and the notification outbox (docs/product.md "Notifications").

- `Notice`: one email notice to one account or contact, recorded with the change that raised
  it. What it says is decided again when it is sent (jobs.outbox). A successful report notice
  also keeps a keyed, version-specific marker to recognize a mailbox on later attempts.
- `JobState`: the last run of each scheduled job, so administrators can see whether the
  scheduler runs at all. One row per job, overwritten by each run; it is not history.
- `JobSettings`: the account the jobs act as (jobs.actor).
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from cases.models import NUMBER_PATTERN

from .registry import REPORT_READY, REPORT_READY_EVENT


class NoticeStatus(models.TextChoices):
    WAITING = "waiting", "Waiting to send"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    NOT_SENT = "not_sent", "Not sent"


class NotSentReason(models.TextChoices):
    NO_LONGER_APPLIES = "no_longer_applies", "No longer applies"
    MAIL_OFF = "mail_off", "Email is off on this deployment"


class Notice(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    contact = models.ForeignKey(
        "clients.ClientContact", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    # A queued report notice stays with this organization even if its recipient moves.
    # Before copy destinations, all report notices served the ordering route alone.
    report_client = models.ForeignKey(
        "clients.Client", on_delete=models.PROTECT, related_name="+", null=True, editable=False
    )
    # Which handler in jobs.registry.NOTICE_TOPICS checks and words this notice.
    topic = models.CharField(max_length=40)
    # The record the notice is about, for the handler to read again at sending.
    object_id = models.PositiveBigIntegerField()
    # The record's number (S26-000123): the only record data a notice carries.
    reference = models.CharField(max_length=20)
    # Event codes the change raised for this recipient; the handler picks the one it sends.
    events = models.JSONField(default=list)
    # Ids and codes only (the replies an event is about, a clock and its due time), never text.
    data = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=10, choices=NoticeStatus.choices, default=NoticeStatus.WAITING
    )
    not_sent_reason = models.CharField(max_length=20, choices=NotSentReason.choices, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    # The class of the last delivery error only: a mail server's message can echo addresses.
    last_error = models.CharField(max_length=80, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    mailbox_marker = models.CharField(max_length=64, blank=True, editable=False, db_default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "email notice"
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=Q(status="waiting"),
                name="notice_waiting_due",
            ),
            models.Index(fields=["status", "-created_at"], name="notice_status_created"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(recipient__isnull=False, contact__isnull=True)
                | Q(recipient__isnull=True, contact__isnull=False, topic=REPORT_READY),
                name="notice_one_recipient",
            ),
            models.CheckConstraint(
                condition=~Q(topic=REPORT_READY)
                | Q(events=[REPORT_READY_EVENT], data={}, reference__regex=NUMBER_PATTERN),
                name="notice_report_fields",
            ),
            models.CheckConstraint(
                condition=Q(report_client__isnull=True) | Q(topic=REPORT_READY),
                name="notice_report_client_only",
            ),
            models.UniqueConstraint(
                fields=["object_id", "recipient"],
                condition=Q(topic=REPORT_READY),
                name="notice_report_account_once",
            ),
            models.UniqueConstraint(
                fields=["object_id", "contact"],
                condition=Q(topic=REPORT_READY),
                name="notice_report_contact_once",
            ),
            models.CheckConstraint(
                condition=(
                    Q(topic=REPORT_READY, status="sent", mailbox_marker__regex="^[0-9a-f]{64}$")
                    | (~Q(topic=REPORT_READY, status="sent") & Q(mailbox_marker=""))
                ),
                name="notice_report_delivery_marker",
            ),
            models.UniqueConstraint(
                fields=["object_id", "mailbox_marker"],
                condition=Q(topic=REPORT_READY, status="sent"),
                name="notice_report_mailbox_once",
            ),
            models.CheckConstraint(
                condition=Q(status="sent", sent_at__isnull=False)
                | (~Q(status="sent") & Q(sent_at__isnull=True)),
                name="notice_sent_at",
            ),
            models.CheckConstraint(
                condition=Q(status="not_sent") & ~Q(not_sent_reason="")
                | ~Q(status="not_sent") & Q(not_sent_reason=""),
                name="notice_not_sent_reason",
            ),
        ]

    def __str__(self):
        return f"Notice {self.pk} about {self.reference}"


class JobOutcome(models.TextChoices):
    RUNNING = "running", "Running"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"


class JobState(models.Model):
    """The last run of one scheduled job (jobs.runner)."""

    name = models.CharField(max_length=60, unique=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_finished_at = models.DateTimeField(null=True, blank=True)
    last_succeeded_at = models.DateTimeField(null=True, blank=True)
    last_outcome = models.CharField(max_length=10, choices=JobOutcome.choices, blank=True)
    # The class of the last error only; the log has the frames.
    last_error = models.CharField(max_length=80, blank=True)
    # What the last run did, as counts (sent: 12, failed: 1).
    last_counts = models.JSONField(default=dict, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["name"]
        verbose_name = "scheduled job state"

    def __str__(self):
        return self.name


class JobSettings(models.Model):
    """The one row of settings for the scheduled jobs: the account they act as. Created the first
    time a job needs it (jobs.actor)."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    # The account the scheduled jobs act as in timelines and audit events (jobs.actor).
    system_account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        verbose_name = "scheduled job settings"
        verbose_name_plural = "scheduled job settings"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="job_settings_single_row"),
        ]

    def __str__(self):
        return "Scheduled job settings"
