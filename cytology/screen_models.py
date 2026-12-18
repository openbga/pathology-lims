"""Permanent, attributed screening history. Only Screening has an audit event.

The database appends its exact contributing slides in the same statement. A
correction and a void are distinct from another person's new screening.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

NOTES_MAX = 4000
REASON_MAX = 1000
INTERNAL_HELP = "Kept in screening history. Do not repeat the patient's name or identifiers here."


class ScreeningAction(models.TextChoices):
    SCREEN = "screen", "Screened"
    CORRECT = "correct", "Notes corrected"
    VOID = "void", "Screening voided"


class Screening(models.Model):
    """One append on one direct slide or cell block of a workflow case."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    # A move back to the same patient must not restore previous coverage. A
    # correction of an unrelated case detail doesn't change the preparation.
    move_sequence = models.PositiveIntegerField()
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    part_revision = models.PositiveIntegerField()
    part_record = models.ForeignKey(
        "cytology.PartRecord", on_delete=models.PROTECT, related_name="+"
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    preparation_revision = models.PositiveIntegerField()
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    action = models.CharField(max_length=7, choices=ScreeningAction)
    notes = models.CharField(max_length=NOTES_MAX, blank=True, help_text=INTERNAL_HELP)
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=INTERNAL_HELP)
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
                name="cytology_screen_workload",
            )
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(slide=None, block__isnull=False) | Q(slide__isnull=False, block=None),
                name="cytology_screen_one_preparation",
            ),
            models.UniqueConstraint(fields=("slide", "number"), name="cytology_screen_slide_once"),
            models.UniqueConstraint(fields=("block", "number"), name="cytology_screen_block_once"),
            models.CheckConstraint(
                condition=Q(number=1, previous=None, action=ScreeningAction.SCREEN, reason="")
                | Q(
                    number__gt=1,
                    previous__isnull=False,
                    action__in=ScreeningAction.values,
                    reason__regex=r"\S",
                ),
                name="cytology_screen_sequence",
            ),
        ]


class ScreeningSlide(models.Model):
    """A checked slide at its reviewed revision. Its code and stain are immutable."""

    screening = models.ForeignKey(Screening, on_delete=models.PROTECT, related_name="slides")
    slide = models.ForeignKey("histology.Slide", on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("screening", "slide"), name="cytology_screen_roster_once"
            ),
        ]
