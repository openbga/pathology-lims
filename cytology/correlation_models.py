"""Append-only comparisons of the findings of two local signed reports."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP

from .gynecology_models import REASON_MAX as REASON_MAX

CAUSE_MAX = 2000


class CorrelationKind(models.TextChoices):
    HISTOLOGY = "histology", "Histology"
    LOOKBACK = "lookback", "Five-year review"


class CorrelationOutcome(models.TextChoices):
    AGREEMENT = "agreement", "Agreement"
    MINOR = "minor", "Minor discrepancy"
    MAJOR = "major", "Major discrepancy"
    UNRELATED = "unrelated", "Not associated"


class CorrelationReview(models.Model):
    """One decision or correction. Keep the issued finding and the shared source separate."""

    trigger = models.ForeignKey("reports.ReportVersion", on_delete=models.PROTECT, related_name="+")
    peer = models.ForeignKey("reports.ReportVersion", on_delete=models.PROTECT, related_name="+")
    trigger_source = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+"
    )
    peer_source = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+"
    )
    trigger_latest = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+"
    )
    peer_latest = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+"
    )
    trigger_case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    peer_case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    trigger_patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, related_name="+"
    )
    peer_patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=CorrelationKind)
    zone = models.CharField(max_length=255)
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    outcome = models.CharField(max_length=10, choices=CorrelationOutcome)
    cause = models.TextField(max_length=CAUSE_MAX, blank=True, help_text=NARRATIVE_HELP)
    affects_care = models.BooleanField(null=True)
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)
    draft = models.ForeignKey(
        "reports.AmendmentDraft", on_delete=models.PROTECT, related_name="+", null=True
    )
    amendment_revision = models.ForeignKey(
        "reports.AmendmentRevision", on_delete=models.PROTECT, related_name="+", null=True
    )
    reuse_draft = models.BooleanField(default=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["trigger", "peer", "number"], name="correlation_review_number"
            )
        ]


class CorrelationRow(models.Model):
    """Read-only projection for list pagination, filtering and dashboard aggregates."""

    id = models.CharField(primary_key=True, max_length=40)
    trigger_id = models.BigIntegerField()
    trigger_case_id = models.BigIntegerField()
    trigger_number = models.CharField(max_length=20)
    trigger_version = models.CharField(max_length=30)
    signed_at = models.DateTimeField()
    trigger_demonstration = models.BooleanField()
    priority = models.ForeignKey("catalog.Priority", on_delete=models.DO_NOTHING, related_name="+")
    is_demonstration = models.BooleanField()
    peer_id = models.BigIntegerField(null=True)
    peer_case_id = models.BigIntegerField(null=True)
    peer_number = models.CharField(max_length=20, null=True)
    peer_version = models.CharField(max_length=30, null=True)
    peer_signed_at = models.DateTimeField(null=True)
    peer_received_at = models.DateTimeField(null=True)
    peer_demonstration = models.BooleanField(null=True)
    kind = models.CharField(max_length=10, choices=CorrelationKind, null=True)
    review_id = models.BigIntegerField(null=True)
    eligible = models.BooleanField()

    class Meta:
        managed = False
        db_table = "cytology_correlation_rows"
        default_permissions = ()
