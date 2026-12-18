"""Permanent laboratory policy, personal assessments and self-reported hours."""

from django.conf import settings
from django.db import models
from django.db.models.functions import Now

NOTE_MAX = 1000
REASON_MAX = 1000
SLIDE_MAX = 2**31 - 1
MONTHS_MAX = 2**15 - 1


class _WorkloadRecord(models.Model):
    sequence = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(db_default=Now())
    zone = models.CharField(max_length=255)
    reason = models.CharField(max_length=REASON_MAX, blank=True)
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        abstract = True
        default_permissions = ()


class WorkloadPolicy(_WorkloadRecord):
    """No policy until the first entry. Each change takes effect on recording."""

    maximum = models.PositiveIntegerField()
    review_months = models.PositiveSmallIntegerField()

    class Meta(_WorkloadRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["sequence"], name="workload_policy_once"),
        ]


class WorkloadLimit(_WorkloadRecord):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    limit = models.PositiveIntegerField()
    assessed_on = models.DateField()

    class Meta(_WorkloadRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["user", "sequence"], name="workload_limit_once"),
        ]


class WorkloadDay(_WorkloadRecord):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    day = models.DateField()
    # Migration 0007 leaves numeric unconstrained until the insert guard checks
    # its scale. A numeric(4,2) column would silently round before the guard.
    hours = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    note = models.CharField(max_length=NOTE_MAX, blank=True)

    class Meta(_WorkloadRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["user", "day", "sequence"], name="workload_day_once"),
        ]
