"""The list reviewed at start, physical observations, first matches and separate embedding.

Each attempt gets its permanent operator and time from its one station scan. The
membership points to the first matching attempt. Later matches retain their own
scans without adding a second cassette to the count.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

NAME_MAX = 120


class Run(models.Model):
    processor = models.CharField(max_length=NAME_MAX)
    program = models.CharField(max_length=NAME_MAX)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)
    expected_count = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ("-started_at", "-pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(expected_count__gt=0, processor__regex=r"\S", program__regex=r"\S"),
                name="processing_run_named_list",
            ),
        ]


class Expected(models.Model):
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="roster")
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    block = models.ForeignKey("histology.Block", on_delete=models.PROTECT, related_name="+")
    case_revision = models.PositiveIntegerField()
    part_revision = models.PositiveIntegerField()
    block_revision = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("run", "block"), name="processing_block_once"),
        ]


class Attempt(models.Model):
    expected = models.ForeignKey(Expected, on_delete=models.PROTECT, related_name="attempts")
    scan = models.OneToOneField("stations.Scan", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()


class Member(models.Model):
    expected = models.OneToOneField(Expected, on_delete=models.PROTECT, related_name="member")
    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()


class End(models.Model):
    run = models.OneToOneField(Run, on_delete=models.PROTECT, related_name="end")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ended_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)

    class Meta:
        default_permissions = ()


class Embedding(models.Model):
    block = models.OneToOneField("histology.Block", on_delete=models.PROTECT, related_name="+")
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    embedded_at = models.DateTimeField(db_default=Now())
    submission_id = models.UUIDField(unique=True)

    class Meta:
        default_permissions = ()
