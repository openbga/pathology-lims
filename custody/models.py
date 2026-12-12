"""Physical locations, their names at the time, and the handling of individual items.

A scan may resolve an item of another case. Like stations.Scan, keep permanent scalar
material keys and check them in PostgreSQL without locking that other case. An observation
points to the handling it saw but does not join the chain of handovers and successful checks.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower, Now

from catalog.models import CODE_HELP, CODE_MAX, CODE_PATTERN, code_format
from stations.models import Kind


class LocationKind(models.TextChoices):
    BENCH = "bench", "Bench"
    PROCESSOR = "processor", "Processor"
    OFFICE = "office", "Office"
    STORAGE = "storage", "Storage"
    EXTERNAL = "external", "Outside the laboratory"


class Location(models.Model):
    code = models.CharField(
        max_length=CODE_MAX,
        validators=[code_format],
        unique=True,
        help_text=CODE_HELP,
        error_messages={"unique": "Another location already uses this code."},
    )
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=LocationKind)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1, editable=False)

    class Meta:
        ordering = ("name", "pk")
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN, kind__in=LocationKind.values) & ~Q(name=""),
                name="custody_location_values",
            ),
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="custody_active_name",
                violation_error_message="Another active location already has this name.",
            ),
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"


class LocationRevision(models.Model):
    """Immutable endpoints. The database keeps one for each change to the catalog."""

    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="revisions")
    revision = models.PositiveIntegerField()
    code = models.CharField(max_length=CODE_MAX)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=10, choices=LocationKind)
    is_active = models.BooleanField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("location", "revision"), name="custody_one_location_revision"
            )
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"


class Action(models.TextChoices):
    OBSERVED = "observed", "Observed"
    VERIFIED = "verified", "Station check"
    CHECKED = "checked", "Slide checked by identifier"
    PLACED = "placed", "Placed"
    MOVED = "moved", "Moved"
    HANDED = "handed", "Handed over"
    SENT = "sent", "Sent outside the laboratory"
    RETURNED = "returned", "Returned to the laboratory"
    CORRECTED = "corrected", "Correction"


class CustodyEvent(models.Model):
    case_id = models.PositiveBigIntegerField(null=True)
    kind = models.CharField(max_length=5, choices=Kind, blank=True)
    item_id = models.PositiveBigIntegerField(null=True)
    action = models.CharField(max_length=10, choices=Action)
    previous = models.ForeignKey("self", on_delete=models.PROTECT, related_name="+", null=True)
    source = models.ForeignKey(
        LocationRevision, on_delete=models.PROTECT, related_name="+", null=True
    )
    destination = models.ForeignKey(
        LocationRevision, on_delete=models.PROTECT, related_name="+", null=True
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(db_default=Now())
    relinquished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    # A correction preserves the handling time. An observation has no handler of its own.
    handler = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    handled_at = models.DateTimeField(null=True)
    reason = models.CharField(max_length=1000, blank=True)
    # One of three kinds of evidence. Keep the attempted location key on unsuccessful scans
    # for retry comparison, never as a destination. Do not retain any submitted identifier.
    scan = models.OneToOneField(
        "stations.Scan", on_delete=models.PROTECT, related_name="custody", null=True
    )
    proposed_location_id = models.PositiveBigIntegerField(null=True)
    checked_slide = models.OneToOneField(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    submission_id = models.UUIDField(unique=True, null=True)
    # True only on a correction whose author explicitly named the corrected handler.
    handler_specified = models.BooleanField(default=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(action__in=Action.values), name="custody_action"),
            models.UniqueConstraint(
                fields=("case_id", "kind", "item_id"),
                condition=Q(previous=None) & ~Q(action=Action.OBSERVED),
                name="custody_one_root",
            ),
            models.UniqueConstraint(
                fields=("previous",),
                condition=Q(previous__isnull=False) & ~Q(action=Action.OBSERVED),
                name="custody_one_successor",
            ),
        ]
        indexes = [
            models.Index(
                fields=("case_id", "kind", "item_id", "-id"),
                condition=~Q(action=Action.OBSERVED),
                name="custody_latest_handling",
            ),
            models.Index(
                fields=("case_id", "kind", "item_id", "occurred_at"),
                name="custody_item_history",
            ),
        ]
