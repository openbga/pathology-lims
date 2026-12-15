"""The selected revisions and checked slides of each attributed primary screening."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP

from .gynecology_models import REASON_MAX


class PrimaryAction(models.TextChoices):
    SCREEN = "screen", "Screened"
    CORRECT = "correct", "Screening corrected"
    VOID = "void", "Screening voided"


class GynecologyScreen(models.Model):
    """One case-wide append. A void leaves its predecessor's selections intact."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    move_sequence = models.PositiveIntegerField()
    merge_sequence = models.PositiveBigIntegerField()
    history = models.ForeignKey(
        "cytology.GynecologyHistory", on_delete=models.PROTECT, related_name="+"
    )
    hold_sequence = models.PositiveBigIntegerField()
    material_sequence = models.PositiveBigIntegerField()
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    action = models.CharField(max_length=7, choices=PrimaryAction)
    interpretation = models.ForeignKey(
        "catalog.GynecologyChoiceRevision", on_delete=models.PROTECT, related_name="+", null=True
    )
    # Like the requisition's preparations, keyed by case part. PostgreSQL requires
    # exactly one active adequacy revision per retained part, on insertion.
    adequacies = models.JSONField()
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["recorded_by", "recorded_at"],
                condition=Q(action="screen"),
                name="cytology_primary_workload",
            )
        ]
        constraints = [
            models.UniqueConstraint(fields=("case", "number"), name="cytology_primary_once"),
            models.CheckConstraint(
                condition=Q(number=1, previous=None, action=PrimaryAction.SCREEN, reason="")
                | Q(
                    number__gt=1,
                    previous__isnull=False,
                    action__in=PrimaryAction.values,
                    reason__regex=r"\S",
                ),
                name="cytology_primary_sequence",
            ),
        ]


class GynecologyScreenSlide(models.Model):
    """Captured automatically, in the same statement as the screening."""

    screening = models.ForeignKey(GynecologyScreen, on_delete=models.PROTECT, related_name="slides")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    part_revision = models.PositiveIntegerField()
    slide = models.ForeignKey("histology.Slide", on_delete=models.PROTECT, related_name="+")
    number = models.PositiveSmallIntegerField()
    revision = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("screening", "slide"), name="cytology_primary_slide_once"
            )
        ]
