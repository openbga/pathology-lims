"""Private, attributable revisions of the gynecologic requisition."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP

TEXT_MAX = 2000
LABEL_MAX = 120
OTHER_MAX = 50
REASON_MAX = 1000


class GynecologyHistory(models.Model):
    """One complete reading. The part's source and its revisions stay on the accession."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    last_menstrual_period = models.TextField(
        max_length=TEXT_MAX, blank=True, help_text=NARRATIVE_HELP
    )
    prior_abnormal_reports = models.TextField(
        max_length=TEXT_MAX, blank=True, help_text=NARRATIVE_HELP
    )
    treatment = models.TextField(max_length=TEXT_MAX, blank=True, help_text=NARRATIVE_HELP)
    biopsy = models.TextField(max_length=TEXT_MAX, blank=True, help_text=NARRATIVE_HELP)
    adjunct_tests = models.TextField(max_length=TEXT_MAX, blank=True, help_text=NARRATIVE_HELP)
    other_history = models.JSONField(default=list, blank=True, help_text=NARRATIVE_HELP)
    preparations = models.JSONField()
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["case", "number"], name="cytology_gynecology_number")
        ]
