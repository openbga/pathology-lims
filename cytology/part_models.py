"""Append-only part details. Source wording and its corrections stay on the accession."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Cast, Now, NullIf

from cases.models import NARRATIVE_HELP

ADEQUACY_MAX = 2000
REASON_MAX = 1000
VOLUME_MAX = 19
VOLUME_PATTERN = r"[0-9]{1,12}(?:\.[0-9]{1,6})?"


def _volume_value():
    # PostgreSQL validates the spelling before the generated cast, so it can never round.
    numeric = models.DecimalField(max_digits=18, decimal_places=6)
    return models.GeneratedField(
        expression=Cast(NullIf("volume", models.Value("")), numeric),
        output_field=numeric,
        db_persist=True,
        null=True,
    )


class PartRecord(models.Model):
    """The part, source revision and case as seen by this recorder.

    Only the newest row supplies current details. A later correction of the
    source changes the part revision that a new screening must acknowledge.
    """

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="cytology_records"
    )
    part_revision = models.PositiveIntegerField()
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    volume = models.CharField("Volume (mL)", max_length=VOLUME_MAX, blank=True)
    volume_value = _volume_value()
    adequacy = models.TextField(max_length=ADEQUACY_MAX, blank=True, help_text=NARRATIVE_HELP)
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["part", "number"], name="cytology_part_number")
        ]
