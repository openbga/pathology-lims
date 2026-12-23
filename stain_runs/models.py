"""A reviewed roster, every station observation, first matches and a single closing record.

The permanent catalog revision supplies the stain and the laboratory's control requirement.
A membership is ordered by its key under the slide lock, independent of wall clock order.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now, Upper

NAME_MAX = 120
REFERENCE_MAX = 120
REASON_MAX = 1000
LOT_NUMBER_MAX = 80


class Reaction(models.TextChoices):
    ACCEPTABLE = "acceptable", "Acceptable"
    UNACCEPTABLE = "unacceptable", "Unacceptable"
    MISSING = "missing", "Missing"


class Outcome(models.TextChoices):
    ACCEPTABLE = "acceptable", "Acceptable"
    UNACCEPTABLE = "unacceptable", "Unacceptable"
    MISSING = "missing", "Missing"
    NOT_REQUIRED = "not_required", "Not required"
    ABANDONED = "abandoned", "Abandoned"


class Run(models.Model):
    stainer = models.CharField(max_length=NAME_MAX)
    stain_revision = models.ForeignKey(
        "catalog.StainRevision", on_delete=models.PROTECT, related_name="+"
    )
    checksum = models.CharField(max_length=64)
    fluorescent = models.BooleanField(null=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)
    expected_count = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ("-started_at", "-pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(expected_count__gt=0, stainer__regex=r"\S"),
                name="stain_run_named_list",
            ),
        ]


class Expected(models.Model):
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="roster")
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    slide = models.ForeignKey("histology.Slide", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    part_revision = models.PositiveIntegerField()
    block_revision = models.PositiveIntegerField(null=True)
    slide_revision = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("run", "slide"), name="stain_run_slide_once"),
        ]


class Attempt(models.Model):
    expected = models.ForeignKey(Expected, on_delete=models.PROTECT, related_name="attempts")
    scan = models.OneToOneField("stations.Scan", on_delete=models.PROTECT, related_name="+")
    review_digest = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()


class Member(models.Model):
    expected = models.OneToOneField(Expected, on_delete=models.PROTECT, related_name="member")
    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, related_name="+")
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="stain_visits", db_index=False
    )

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=("slide", "-id"), name="stain_run_slide_history")]


class Result(models.Model):
    run = models.OneToOneField(Run, on_delete=models.PROTECT, related_name="result")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ended_at = models.DateTimeField(db_default=Now(), db_index=True)
    submission_id = models.UUIDField(unique=True)
    outcome = models.CharField(max_length=12, choices=Outcome)
    control_reference = models.CharField(max_length=REFERENCE_MAX, blank=True)
    reaction = models.CharField(max_length=12, choices=Reaction, blank=True)
    positive = models.CharField(max_length=12, choices=Reaction, blank=True)
    negative = models.CharField(max_length=12, choices=Reaction, blank=True)
    reason = models.CharField(max_length=REASON_MAX, blank=True)

    class Meta:
        default_permissions = ()


class Lot(models.Model):
    """One reagent or antibody lot used on a run, as an append-only entry.

    A correction or a removal is a new entry with a reason that replaces the earlier one. The lots
    of a run are its entries that nothing replaces and that are not removals (stain_runs.lots).
    """

    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="lots")
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="replacement", null=True
    )
    removed = models.BooleanField(default=False)
    name = models.CharField(max_length=NAME_MAX)
    manufacturer = models.CharField(max_length=NAME_MAX)
    lot_number = models.CharField(max_length=LOT_NUMBER_MAX)
    expires_on = models.DateField()
    reason = models.CharField(max_length=REASON_MAX, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(name__regex=r"\S", manufacturer__regex=r"\S", lot_number__regex=r"\S"),
                name="stain_run_lot_named",
            ),
            models.CheckConstraint(
                condition=Q(replaces__isnull=True, removed=False)
                | Q(replaces__isnull=False, reason__regex=r"\S"),
                name="stain_run_lot_change_reason",
            ),
        ]
        indexes = [
            models.Index(Upper("lot_number"), Upper("name"), name="stain_run_lot_trace"),
        ]
