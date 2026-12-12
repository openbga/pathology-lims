"""One order per requested output and an append-only record of what happened to it.

Before sign-out an output names a real slide. After sign-out it is numbered within
the order, so no action here can change a slide on the released case. A result is
part of the signed addendum and is never copied here.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from catalog.models import CODE_MAX
from stain_runs.models import NAME_MAX, REASON_MAX, REFERENCE_MAX, Outcome, Reaction


class Kind(models.TextChoices):
    LEVEL = "level", "Level"
    DEEPER = "deeper", "Deeper section"
    RECUT = "recut", "Recut"
    UNSTAINED = "unstained", "Unstained slide"
    SPECIAL = "special", "Special stain"
    IHC = "ihc", "Immunohistochemistry"
    ISH = "ish", "In situ hybridization"


def order_number(case_number, sequence):
    return f"{case_number}-FWORK-{sequence}"


class PanelOrder(models.Model):
    """One submission, frozen panel and procedure as reviewed on its part.

    The orders carry their own case, source, authority, time, reason and audit.
    All positions must be present and agree before the transaction can commit.
    """

    submission_id = models.UUIDField(unique=True)
    panel_revision = models.ForeignKey(
        "catalog.MarkerPanelRevision", on_delete=models.PROTECT, related_name="+"
    )
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    part_revision = models.PositiveIntegerField()
    procedure = models.ForeignKey("catalog.Procedure", on_delete=models.PROTECT, related_name="+")
    procedure_revision = models.PositiveIntegerField()
    procedure_code = models.CharField(max_length=CODE_MAX)
    procedure_name = models.CharField(max_length=80)

    class Meta:
        default_permissions = ()


class Order(models.Model):
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, null=True, related_name="+"
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, null=True, related_name="+"
    )
    kind = models.CharField(max_length=12, choices=Kind)
    stain_revision = models.ForeignKey(
        "catalog.StainRevision", on_delete=models.PROTECT, null=True, related_name="+"
    )
    checksum = models.CharField(max_length=64, blank=True)
    ordered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    ordered_at = models.DateTimeField(db_default=Now(), db_index=True)
    reason = models.CharField(max_length=REASON_MAX)
    assignment = models.ForeignKey(
        "signout.Assignment", on_delete=models.PROTECT, null=True, related_name="+"
    )
    target = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, null=True, related_name="+"
    )
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, related_name="replacement"
    )
    panel_order = models.ForeignKey(
        PanelOrder, on_delete=models.PROTECT, null=True, related_name="orders"
    )
    panel_position = models.PositiveIntegerField(null=True)
    submission_id = models.UUIDField(unique=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        verbose_name = "further work order"
        constraints = [
            models.UniqueConstraint(fields=("case", "sequence"), name="further_order_sequence"),
            models.UniqueConstraint(
                fields=("panel_order", "panel_position"), name="further_panel_position_once"
            ),
            models.CheckConstraint(
                condition=Q(panel_order=None, panel_position=None)
                | Q(
                    panel_order__isnull=False,
                    panel_position__isnull=False,
                    panel_position__gt=0,
                    kind__in=(Kind.IHC, Kind.ISH),
                    replaces=None,
                ),
                name="further_panel_member",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=Kind.values, reason__regex=r"\S", sequence__gt=0),
                name="further_order_request",
            ),
            models.CheckConstraint(
                condition=Q(slide=None, block__isnull=False) | Q(block=None, slide__isnull=False),
                name="further_order_source",
            ),
            models.CheckConstraint(
                condition=Q(target=None, assignment__isnull=False)
                | Q(assignment=None, target__isnull=False),
                name="further_order_mode",
            ),
            models.CheckConstraint(
                condition=Q(kind=Kind.UNSTAINED, stain_revision=None, checksum="")
                | (
                    ~Q(kind=Kind.UNSTAINED)
                    & Q(stain_revision__isnull=False, checksum__regex=r"^[0-9a-f]{64}$")
                ),
                name="further_order_revision",
            ),
        ]


class EventKind(models.TextChoices):
    OUTPUT = "output", "Output recorded"
    REJECTED = "rejected", "Output rejected"
    CANCELLED = "cancelled", "Order cancelled"
    INVALIDATED = "invalidated", "Completion withdrawn"
    STAINED = "stained", "Stained"
    STARTED = "started", "Stain run started"
    SCANNED = "scanned", "Identifier checked"
    ENDED = "ended", "Stain run ended"
    ABANDONED = "abandoned", "Stain run abandoned"
    COMPLETED = "completed", "Order completed"


class Observation(models.TextChoices):
    MATCHED = "matched", "Matched"
    MISMATCH = "mismatch", "Did not match"
    ALREADY = "already", "Already counted"


class Event(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="events")
    sequence = models.PositiveIntegerField()
    kind = models.CharField(max_length=12, choices=EventKind)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now())
    reason = models.CharField(max_length=REASON_MAX, blank=True)
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, null=True, related_name="+"
    )
    output_number = models.PositiveIntegerField(null=True)
    submission_id = models.UUIDField(unique=True, default=uuid.uuid4)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    # A signed-case run belongs to one output. Its start event identifies the
    # run. Every observation, result or abandonment names that start.
    run = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    stainer = models.CharField(max_length=NAME_MAX, blank=True)
    fluorescent = models.BooleanField(null=True)
    observation = models.CharField(max_length=12, choices=Observation, blank=True)
    match_digest = models.CharField(max_length=64, blank=True)
    outcome = models.CharField(max_length=12, choices=Outcome, blank=True)
    control_reference = models.CharField(max_length=REFERENCE_MAX, blank=True)
    reaction = models.CharField(max_length=12, choices=Reaction, blank=True)
    positive = models.CharField(max_length=12, choices=Reaction, blank=True)
    negative = models.CharField(max_length=12, choices=Reaction, blank=True)

    class Meta:
        default_permissions = ()
        verbose_name = "further work event"
        constraints = [
            models.UniqueConstraint(fields=("order", "sequence"), name="further_event_sequence"),
            models.UniqueConstraint(
                fields=("slide",), condition=Q(kind=EventKind.OUTPUT), name="further_slide_once"
            ),
            models.UniqueConstraint(
                fields=("order", "output_number"),
                condition=Q(kind=EventKind.OUTPUT),
                name="further_output_once",
            ),
            models.UniqueConstraint(
                fields=("run",),
                condition=Q(observation=Observation.MATCHED),
                name="further_one_match",
            ),
            models.UniqueConstraint(
                fields=("run",),
                condition=Q(kind__in=(EventKind.ENDED, EventKind.ABANDONED)),
                name="further_run_closed_once",
            ),
            models.CheckConstraint(
                condition=Q(sequence__gt=0, kind__in=EventKind.values),
                name="further_event_recorded",
            ),
        ]
