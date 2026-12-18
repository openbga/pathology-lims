"""Evidence of an outside consultation, kept independently of local case work.

The case's insert trigger fixes the route. A source or label correction appends
a revision. The part, block or slide and its first custody event never change.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP, TransactionId
from histology.models import block_label, slide_label
from stations.models import Kind

from .return_models import ReturnAction as ReturnAction
from .return_models import ReturnBatch as ReturnBatch
from .return_models import ReturnLine as ReturnLine
from .return_models import ReturnRevision as ReturnRevision

PROTECTED_FIELDS = ("designation", "marking", "description")
DIAGNOSIS_LIMIT = 10_000


class Consultation(models.Model):
    case = models.OneToOneField(
        "cases.Case", primary_key=True, on_delete=models.PROTECT, related_name="consultation"
    )
    transaction_id = models.BigIntegerField(db_default=TransactionId(), editable=False)

    class Meta:
        default_permissions = ()


class SourceRevision(models.Model):
    """One reviewed transcription and the exact referring party selection."""

    consultation = models.ForeignKey(Consultation, on_delete=models.PROTECT, related_name="sources")
    sequence = models.PositiveIntegerField()
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="+")
    client_revision = models.PositiveIntegerField()
    site = models.ForeignKey(
        "clients.ClientSite", null=True, on_delete=models.PROTECT, related_name="+"
    )
    site_revision = models.PositiveIntegerField(null=True)
    clinician = models.ForeignKey("clients.Clinician", on_delete=models.PROTECT, related_name="+")
    clinician_revision = models.PositiveIntegerField()
    affiliation = models.ForeignKey(
        "clients.ClinicianAffiliation", on_delete=models.PROTECT, related_name="+"
    )
    affiliation_revision = models.PositiveIntegerField()
    reference = models.CharField(max_length=60)
    diagnosis = models.TextField(max_length=DIAGNOSIS_LIMIT, help_text=NARRATIVE_HELP)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now(), editable=False)
    reason = models.TextField(max_length=2000, blank=True, help_text=NARRATIVE_HELP)
    # Any changes to values also held on Case must have this paired correction.
    correction = models.OneToOneField(
        "cases.CaseCorrection", null=True, on_delete=models.PROTECT, related_name="+"
    )
    submission_digest = models.CharField(max_length=64, blank=True, editable=False)

    class Meta:
        default_permissions = ()
        ordering = ("consultation", "sequence")
        constraints = [
            models.UniqueConstraint(
                fields=["consultation", "sequence"], name="consultation_source_order"
            ),
            models.CheckConstraint(
                condition=Q(
                    sequence=1,
                    previous=None,
                    correction=None,
                    reason="",
                    submission_digest__regex=r"^[a-f0-9]{64}$",
                )
                | (Q(sequence__gt=1, previous__isnull=False, submission_digest="") & ~Q(reason="")),
                name="consultation_source_origin",
            ),
        ]


class ReceiptKind(models.TextChoices):
    TISSUE = "tissue", "Tissue container"
    BLOCK = "block", "Block"
    SLIDE = "slide", "Slide"


class ReceiptLine(models.Model):
    """One physical object. Only a received tissue container uses the part's own label."""

    consultation = models.ForeignKey(Consultation, on_delete=models.PROTECT, related_name="lines")
    sequence = models.PositiveIntegerField()
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="receipt_lines")
    kind = models.CharField(max_length=6, choices=ReceiptKind)
    block = models.OneToOneField(
        "histology.Block", null=True, on_delete=models.PROTECT, related_name="receipt_line"
    )
    slide = models.OneToOneField(
        "histology.Slide", null=True, on_delete=models.PROTECT, related_name="receipt_line"
    )
    placement = models.OneToOneField(
        "custody.CustodyEvent", on_delete=models.PROTECT, related_name="+"
    )
    received_at = models.DateTimeField()
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now(), editable=False)

    class Meta:
        default_permissions = ()
        ordering = ("consultation", "sequence")
        constraints = [
            models.UniqueConstraint(
                fields=["consultation", "sequence"], name="consultation_line_order"
            ),
            models.UniqueConstraint(
                fields=["part"],
                condition=Q(kind=ReceiptKind.TISSUE),
                name="consultation_tissue_once",
            ),
            models.CheckConstraint(
                condition=Q(kind=ReceiptKind.TISSUE, block=None, slide=None)
                | Q(kind=ReceiptKind.BLOCK, block__isnull=False, slide=None)
                | Q(kind=ReceiptKind.SLIDE, block=None, slide__isnull=False),
                name="consultation_line_identity",
            ),
        ]

    @property
    def material_kind(self):
        return Kind.PART if self.kind == ReceiptKind.TISSUE else Kind(self.kind)

    @property
    def item_id(self):
        return self.block_id or self.slide_id or self.part_id

    @property
    def label(self):
        part = self.part
        if self.block_id:
            return block_label(part.case.number, part.designator, self.block.number)
        if self.slide_id:
            slide = self.slide
            return slide_label(
                part.case.number, part.designator, slide.block and slide.block.number, slide.number
            )
        return part.label


class ReceiptRevision(models.Model):
    """The outside wording as supplied. Each protected string is revealed separately."""

    line = models.ForeignKey(ReceiptLine, on_delete=models.PROTECT, related_name="revisions")
    sequence = models.PositiveIntegerField()
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="+")
    designation = models.CharField(max_length=120, blank=True)
    marking = models.CharField(max_length=120, blank=True)
    description = models.CharField(max_length=1000, blank=True)
    unmarked = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now(), editable=False)
    reason = models.TextField(max_length=2000, blank=True, help_text=NARRATIVE_HELP)

    class Meta:
        default_permissions = ()
        ordering = ("line", "sequence")
        constraints = [
            models.UniqueConstraint(
                fields=["line", "sequence"], name="consultation_revision_order"
            ),
            models.CheckConstraint(
                condition=Q(sequence=1, previous=None, reason="")
                | (Q(sequence__gt=1, previous__isnull=False) & ~Q(reason="")),
                name="consultation_revision_origin",
            ),
            models.CheckConstraint(
                condition=Q(unmarked=True, marking="") | (Q(unmarked=False) & ~Q(marking="")),
                name="consultation_marking_explicit",
            ),
        ]
