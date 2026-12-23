"""Paper receipts kept while the application was unavailable, matched to cases afterwards.

An Outage is one paper receipt log: the period it covers and, once a supervisor has checked it, the
number of receipts on the paper. A PaperReceipt is one line of that log: the temporary number, who
received the specimens and when, and what became of it (`outcome`). Its number is unique within its
outage whatever the case of its letters. It never names a patient.

A PaperReceiptChange keeps the receipt as it stood after each change, with the reason: the earlier
match stays on record when a match is corrected. Changes are never changed or deleted, and a closed
list takes no change until a supervisor opens it again (migration 0002). Everything is written by
outages.services, which audits it.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper
from django.utils import timezone

NUMBER_MAX = 30
REASON_MAX = 1000


class Outage(models.Model):
    started_at = models.DateTimeField("Paper log started")
    ended_at = models.DateTimeField("Paper log ended")
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    opened_at = models.DateTimeField(default=timezone.now)
    # The receipts counted on the paper log, and who checked the list against it. Cleared when the
    # list is opened again; the change history keeps them.
    paper_total = models.PositiveIntegerField(null=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    closed_at = models.DateTimeField(null=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-started_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(ended_at__gt=F("started_at")), name="outages_outage_period"
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True, closed_by__isnull=True, paper_total=None)
                | Q(closed_at__isnull=False, closed_by__isnull=False, paper_total__isnull=False),
                name="outages_outage_closed_whole",
            ),
        ]

    def __str__(self):
        return f"Outage {self.pk}"


class Outcome(models.TextChoices):
    UNMATCHED = "unmatched", "Unmatched"
    MATCHED = "matched", "Matched"
    NO_CASE = "no_case", "No case needed"
    NOT_ON_LOG = "not_on_log", "Not on the paper log"


class PaperReceipt(models.Model):
    outage = models.ForeignKey(Outage, on_delete=models.PROTECT, related_name="receipts")
    number = models.CharField("Temporary number", max_length=NUMBER_MAX)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    received_at = models.DateTimeField("Received")
    outcome = models.CharField(max_length=12, choices=Outcome, default=Outcome.UNMATCHED)
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+", null=True)
    # A supervisor confirmed this match although another receipt names the case, or although the
    # case is cancelled. Both are cleared when the match changes.
    shared_confirmed = models.BooleanField(default=False)
    cancelled_confirmed = models.BooleanField(default=False)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    entered_at = models.DateTimeField(default=timezone.now)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint("outage", Upper("number"), name="outages_receipt_number_once"),
            models.CheckConstraint(
                condition=Q(number__regex=r"[0-9]"), name="outages_receipt_number_digit"
            ),
            models.CheckConstraint(
                condition=Q(outcome=Outcome.MATCHED, case__isnull=False)
                | Q(
                    outcome__in=[Outcome.UNMATCHED, Outcome.NO_CASE, Outcome.NOT_ON_LOG],
                    case__isnull=True,
                    shared_confirmed=False,
                    cancelled_confirmed=False,
                ),
                name="outages_receipt_matched_to_case",
            ),
        ]

    def __str__(self):
        return self.number


class ChangeKind(models.TextChoices):
    ENTERED = "entered", "Receipt entered"
    DETAILS = "details", "Details corrected"
    MATCHED = "matched", "Matched to a case"
    ACCESSIONED = "accessioned", "Case accessioned from the receipt"
    UNMATCHED = "unmatched", "Match removed"
    CONFIRMED = "confirmed", "Match confirmed"
    NO_CASE = "no_case", "No case needed"
    NOT_ON_LOG = "not_on_log", "Not on the paper log"


class PaperReceiptChange(models.Model):
    receipt = models.ForeignKey(PaperReceipt, on_delete=models.PROTECT, related_name="changes")
    sequence = models.PositiveIntegerField()  # the receipt's revision after the change
    kind = models.CharField(max_length=12, choices=ChangeKind)
    number = models.CharField(max_length=NUMBER_MAX)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    received_at = models.DateTimeField()
    outcome = models.CharField(max_length=12, choices=Outcome)
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+", null=True)
    reason = models.TextField(max_length=REASON_MAX, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["receipt", "sequence"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "sequence"], name="outages_change_sequence_once"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["entered", "matched", "accessioned"])
                | Q(reason__regex=r"\S"),
                name="outages_change_reason",
            ),
        ]
