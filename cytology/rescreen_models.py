"""The selection ledger and independent reviews of first negative gynecologic screenings."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP

from .gynecology_models import REASON_MAX


class _Attributed(models.Model):
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        abstract = True
        default_permissions = ()


class RescreenPolicy(_Attributed):
    sequence = models.PositiveIntegerField(unique=True)
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    percent = models.PositiveSmallIntegerField()
    reason = models.CharField(max_length=REASON_MAX)

    class Meta(_Attributed.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(percent__range=(10, 100)), name="rescreen_policy_percent"
            )
        ]


class RescreenEnrollment(_Attributed):
    """One membership per case. The first primary in a group supplies the group key."""

    case = models.OneToOneField("cases.Case", on_delete=models.PROTECT, related_name="+")
    primary = models.OneToOneField(
        "cytology.GynecologyScreen", on_delete=models.PROTECT, related_name="+"
    )
    policy = models.ForeignKey(RescreenPolicy, on_delete=models.PROTECT, related_name="+")
    group_id = models.PositiveBigIntegerField(db_index=True)


class RescreenDraw(_Attributed):
    """At most ten enrollment IDs, ordered once by PostgreSQL at closure."""

    group_id = models.PositiveBigIntegerField(unique=True)
    policy = models.ForeignKey(RescreenPolicy, on_delete=models.PROTECT, related_name="+")
    cause = models.CharField(max_length=10)
    algorithm = models.PositiveSmallIntegerField(default=1)
    members = models.PositiveSmallIntegerField(editable=False)
    quota = models.PositiveSmallIntegerField(editable=False)
    ranking = ArrayField(models.BigIntegerField(), editable=False)
    winners = ArrayField(models.BigIntegerField(), editable=False)
    mandatory = ArrayField(models.BigIntegerField(), editable=False)
    replacements = ArrayField(models.BigIntegerField(), editable=False)


class _CaseRecord(_Attributed):
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    primary = models.ForeignKey(
        "cytology.GynecologyScreen", on_delete=models.PROTECT, related_name="+"
    )
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)

    class Meta(_Attributed.Meta):
        abstract = True


class RescreenMark(_CaseRecord):
    """A late mark on a drawn case can also add one still-open member of the same group."""

    case = models.OneToOneField("cases.Case", on_delete=models.PROTECT, related_name="+")
    supplement = models.OneToOneField(
        RescreenEnrollment, on_delete=models.PROTECT, related_name="+", null=True
    )
    exhausted = models.BooleanField(default=False)


class _Review(_CaseRecord):
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )

    class Meta(_CaseRecord.Meta):
        abstract = True
        constraints = [models.UniqueConstraint(fields=["case", "number"], name="%(class)s_number")]


class RescreenAction(models.TextChoices):
    RESCREEN = "rescreen", "Rescreened"
    CORRECT = "correct", "Rescreen corrected"
    VOID = "void", "Rescreen voided"


class RescreenResult(_Review):
    action = models.CharField(max_length=8, choices=RescreenAction)
    interpretation = models.ForeignKey(
        "catalog.GynecologyChoiceRevision", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta(_Review.Meta):
        indexes = [
            models.Index(
                fields=["recorded_by", "recorded_at"],
                condition=Q(action="rescreen"),
                name="cytology_rescreen_workload",
            )
        ]


class RescreenDecision(_Review):
    result = models.ForeignKey(RescreenResult, on_delete=models.PROTECT, related_name="+")
    interpretation = models.ForeignKey(
        "catalog.GynecologyChoiceRevision", on_delete=models.PROTECT, related_name="+"
    )
