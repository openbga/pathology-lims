"""An immutable request and its amendments, exact material and individual return scans."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from stations.models import Kind

TEST_MAX = 1000
CARRIER_MAX = TRACKING_MAX = 160
REASON_MAX = 1000
NUMBER_WORD = "-SEND-"


def dispatch_number(case_number, sequence):
    return f"{case_number}{NUMBER_WORD}{sequence}"


class DispatchAction(models.TextChoices):
    SENT = "sent", "Sent"
    CORRECTED = "corrected", "Details corrected"
    CANCELLED = "cancelled", "Report request cancelled"
    VOIDED = "voided", "Send-out voided"


class ReturnOutcome(models.TextChoices):
    MATCHED = "matched", "Returned"
    MISMATCH = "mismatch", "Did not match"


class Dispatch(models.Model):
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    laboratory_revision = models.ForeignKey(
        "LaboratoryRevision", on_delete=models.PROTECT, related_name="+"
    )
    item_count = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("case", "sequence"), name="referrals_dispatch_once"),
            models.CheckConstraint(
                condition=Q(sequence__gt=0, item_count__gt=0), name="referrals_dispatch_roster"
            ),
        ]


class DispatchRevision(models.Model):
    """The first entry records the send. Corrections and decisions retain earlier details."""

    dispatch = models.ForeignKey(Dispatch, on_delete=models.PROTECT, related_name="revisions")
    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=10, choices=DispatchAction)
    test = models.CharField(max_length=TEST_MAX)
    sent_on = models.DateField()
    time_zone = models.CharField(max_length=128)
    carrier = models.CharField(max_length=CARRIER_MAX)
    tracking_number = models.CharField(max_length=TRACKING_MAX)
    reason = models.CharField(max_length=REASON_MAX, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    target = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+", null=True
    )
    recorded_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("dispatch", "sequence"), name="referrals_dispatch_revision_once"
            ),
            models.CheckConstraint(
                condition=Q(test__regex=r"\S", carrier__regex=r"\S", tracking_number__regex=r"\S")
                & (
                    Q(sequence=1, action=DispatchAction.SENT, reason="")
                    | Q(
                        sequence__gt=1,
                        action__in=(
                            DispatchAction.CORRECTED,
                            DispatchAction.CANCELLED,
                            DispatchAction.VOIDED,
                        ),
                        reason__regex=r"\S",
                    )
                ),
                name="referrals_dispatch_details",
            ),
        ]


class DispatchLine(models.Model):
    """Use custody's permanent typed item keys, including slides with no block."""

    dispatch = models.ForeignKey(Dispatch, on_delete=models.PROTECT, related_name="lines")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=5, choices=Kind)
    item_id = models.PositiveBigIntegerField()
    sent = models.OneToOneField("custody.CustodyEvent", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("dispatch", "kind", "item_id"), name="referrals_dispatch_item_once"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=(Kind.BLOCK, Kind.SLIDE)), name="referrals_dispatch_kind"
            ),
        ]
        indexes = [models.Index(fields=("kind", "item_id"), name="referrals_item_history")]


class ReturnAttempt(models.Model):
    """Only an exact match has a custody entry. Never persist a scanned string."""

    line = models.ForeignKey(DispatchLine, on_delete=models.PROTECT, related_name="attempts")
    outcome = models.CharField(max_length=10, choices=ReturnOutcome)
    returned = models.OneToOneField(
        "custody.CustodyEvent", on_delete=models.PROTECT, related_name="+", null=True
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    target = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+", null=True
    )
    recorded_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)
    # Bind successful matches to the exact identifier. On a mismatch bind just the
    # expected line and the choice for retry comparison, never the attempted input.
    review_digest = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("line",),
                condition=Q(outcome=ReturnOutcome.MATCHED),
                name="referrals_one_return",
            ),
            models.CheckConstraint(
                condition=Q(review_digest__regex=r"^[0-9a-f]{64}$")
                & (
                    Q(outcome=ReturnOutcome.MISMATCH, returned=None)
                    | Q(outcome=ReturnOutcome.MATCHED, returned__isnull=False)
                ),
                name="referrals_return_evidence",
            ),
        ]
