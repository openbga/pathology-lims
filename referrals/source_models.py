"""Original PDFs are attachment records. Each correction keeps the previous original."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from .dispatch_models import REASON_MAX

NUMBER_MAX = 160


class SourceAction(models.Model):
    """Case, patient and signature context reviewed for this action."""

    dispatch_revision = models.ForeignKey(
        "DispatchRevision", on_delete=models.PROTECT, related_name="+"
    )
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    patient_revision = models.PositiveIntegerField()
    move = models.ForeignKey(
        "cases.CaseCorrection", on_delete=models.PROTECT, related_name="+", null=True
    )
    target = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+", null=True
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)

    class Meta:
        abstract = True
        default_permissions = ()


class SourceManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().defer("report_number")

    def with_number(self):
        return super().get_queryset()


class Source(SourceAction):
    dispatch = models.ForeignKey("Dispatch", on_delete=models.PROTECT, related_name="sources")
    sequence = models.PositiveIntegerField()
    report_number = models.CharField(max_length=NUMBER_MAX)
    location_count = models.PositiveIntegerField()
    patient_confirmed = models.BooleanField(default=False)
    reason = models.CharField(max_length=REASON_MAX, blank=True)

    objects = SourceManager()

    class Meta(SourceAction.Meta):
        base_manager_name = "objects"
        constraints = [
            models.UniqueConstraint(fields=("dispatch", "sequence"), name="referrals_source_once"),
            models.CheckConstraint(
                condition=Q(report_number__regex=r"\S", location_count__gt=0)
                & (Q(sequence=1, reason="") | Q(sequence__gt=1, reason__regex=r"\S")),
                name="referrals_source_details",
            ),
        ]


class SourceLocation(models.Model):
    """The performing locations in the order shown on this outside report."""

    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="locations")
    position = models.PositiveIntegerField()
    laboratory_revision = models.ForeignKey(
        "LaboratoryRevision", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ("position",)
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("source", "position"), name="referrals_source_position_once"
            ),
            models.UniqueConstraint(
                fields=("source", "laboratory_revision"), name="referrals_source_place_once"
            ),
            models.CheckConstraint(condition=Q(position__gt=0), name="referrals_source_position"),
        ]


class SourceReview(SourceAction):
    """An explicit decision to use this original after the case moved to a patient."""

    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="reviews")
    reason = models.CharField(max_length=REASON_MAX)

    class Meta(SourceAction.Meta):
        constraints = [
            models.UniqueConstraint(fields=("source", "move"), name="referrals_source_move_once"),
            models.CheckConstraint(
                condition=Q(move__isnull=False, reason__regex=r"\S"),
                name="referrals_source_review_reason",
            ),
        ]


class SourceWithdrawal(SourceAction):
    """The supervisor's evidence. The attachment retains the reason and the PDF."""

    source = models.OneToOneField(Source, on_delete=models.PROTECT, related_name="withdrawal")


class WaitStop(models.Model):
    """A supervisor's decision to stop waiting for a replacement of one withdrawn original. It
    belongs to that withdrawal alone: the request stays open and can still receive an original."""

    withdrawal = models.OneToOneField(
        SourceWithdrawal, on_delete=models.PROTECT, related_name="wait_stop"
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=REASON_MAX)
    recorded_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="referrals_wait_stop_reason"
            ),
        ]
