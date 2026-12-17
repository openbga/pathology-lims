"""Identifier checks, including failures, and each fresh count of a case's slides.

An item key is the record type and primary key. A wrong scan may name a record of another
case. These keys, like the access log's, retain the reference without locking that other
case. Case and material keys are permanent. No submitted text is kept.
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class Station(models.TextChoices):
    LOOKUP = "lookup", "Scan"
    GROSSING = "grossing", "Grossing"
    PROCESSING = "processing", "Processing"
    EMBEDDING = "embedding", "Embedding"
    MICROTOMY = "microtomy", "Microtomy"
    STAINING = "staining", "Staining"
    ASSEMBLY = "assembly", "Case assembly"


class Kind(models.TextChoices):
    CASE = "case", "Case"
    PART = "part", "Part"
    BLOCK = "block", "Block"
    SLIDE = "slide", "Slide"


class Outcome(models.TextChoices):
    FOUND = "found", "Found"
    UNKNOWN = "unknown", "Not found"
    MATCHED = "matched", "Match"
    MISMATCH = "mismatch", "Mismatch"
    ALREADY = "already", "Already scanned"
    STALE = "stale", "Work changed"


class Inventory(models.Model):
    """Each explicit start freezes the listed slides. The last start on a case is current."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(default=timezone.now)
    submission_id = models.UUIDField(unique=True)
    slide_ids = ArrayField(models.PositiveBigIntegerField())
    material = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(slide_ids__len__gt=0, material__regex="^[0-9a-f]{64}$"),
                name="stations_inventory_list",
            ),
        ]


class Scan(models.Model):
    """One authorized submission, with its selected source and any item it resolved to."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    scanned_at = models.DateTimeField(default=timezone.now)
    submission_id = models.UUIDField(unique=True)
    station = models.CharField(max_length=10, choices=Station)
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+", null=True)
    source_kind = models.CharField(max_length=5, choices=Kind, blank=True)
    source_id = models.PositiveBigIntegerField(null=True)
    material = models.CharField(max_length=64, blank=True)
    # For a child check, the successful source scan from this same operator and selection.
    confirmed = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    inventory = models.ForeignKey(Inventory, on_delete=models.PROTECT, null=True, related_name="+")
    scanned_case_id = models.PositiveBigIntegerField(null=True)
    scanned_kind = models.CharField(max_length=5, choices=Kind, blank=True)
    scanned_id = models.PositiveBigIntegerField(null=True)
    outcome = models.CharField(max_length=10, choices=Outcome)

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(
                fields=("scanned_case_id", "scanned_kind", "scanned_id"),
                name="stations_scanned_item",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    station=Station.LOOKUP,
                    source_kind="",
                    source_id=None,
                    material="",
                    confirmed=None,
                    inventory=None,
                    outcome__in=(Outcome.FOUND, Outcome.UNKNOWN),
                )
                | (
                    Q(
                        case__isnull=False,
                        source_id__gt=0,
                        source_id__isnull=False,
                        material__regex="^[0-9a-f]{64}$",
                        outcome__in=(
                            Outcome.MATCHED,
                            Outcome.MISMATCH,
                            Outcome.UNKNOWN,
                            Outcome.ALREADY,
                            Outcome.STALE,
                        ),
                    )
                    & (
                        Q(station=Station.GROSSING, source_kind=Kind.PART, inventory=None)
                        | Q(
                            station__in=(Station.PROCESSING, Station.EMBEDDING),
                            source_kind=Kind.BLOCK,
                            confirmed=None,
                            inventory=None,
                        )
                        | Q(
                            station=Station.MICROTOMY,
                            source_kind__in=(Kind.PART, Kind.BLOCK),
                            inventory=None,
                        )
                        | Q(
                            station=Station.STAINING,
                            source_kind=Kind.SLIDE,
                            confirmed=None,
                            inventory=None,
                        )
                        | Q(
                            station=Station.ASSEMBLY,
                            source_kind=Kind.CASE,
                            source_id=F("case"),
                            confirmed=None,
                            inventory__isnull=False,
                        )
                    )
                ),
                name="stations_scan_selection",
            ),
            models.CheckConstraint(
                condition=Q(
                    scanned_kind="",
                    scanned_id=None,
                    scanned_case_id=None,
                    outcome__in=(Outcome.UNKNOWN, Outcome.STALE),
                )
                | (
                    Q(
                        scanned_kind__in=Kind.values,
                        scanned_id__isnull=False,
                        scanned_case_id__isnull=False,
                        scanned_id__gt=0,
                        scanned_case_id__gt=0,
                    )
                    & ~Q(outcome=Outcome.UNKNOWN)
                ),
                name="stations_scan_resolution",
            ),
            models.CheckConstraint(
                condition=~Q(outcome=Outcome.ALREADY) | Q(station=Station.ASSEMBLY),
                name="stations_repeat_inventory",
            ),
            models.UniqueConstraint(
                fields=("inventory", "scanned_id"),
                condition=Q(station=Station.ASSEMBLY, outcome=Outcome.MATCHED),
                name="stations_count_slide_once",
            ),
        ]
