"""A numbered consultation during surgery, its reported facts and its reviews.

Receipt, Result and Correlation each have one append-only chain per entry.
The case lock orders their saves. The database checks each successor and
keeps a result's selected material together with the original revision.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

PRELIMINARY_LIMIT = 4000
REASON_LIMIT = 2000


class Kind(models.TextChoices):
    FROZEN = "frozen", "Frozen section"
    TOUCH = "touch", "Touch preparation"
    GROSS = "gross", "Gross only"


class Outcome(models.TextChoices):
    AGREEMENT = "agreement", "Agreement"
    DEFERRED = "deferred", "Deferred"
    MINOR = "minor", "Minor discrepancy"
    MAJOR = "major", "Major discrepancy"


class Entry(models.Model):
    """The part and case number of this consultation never change."""

    case = models.ForeignKey(
        "cases.Case", on_delete=models.PROTECT, related_name="intraoperative_entries"
    )
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ["case_id", "number"]
        constraints = [
            models.UniqueConstraint(fields=["case", "number"], name="intraoperative_number_once"),
            models.CheckConstraint(condition=Q(number__gt=0), name="intraoperative_number_valid"),
        ]


class Revision(models.Model):
    revision = models.PositiveIntegerField()
    supersedes = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replacement"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_by_name = models.CharField(max_length=320)
    recorded_at = models.DateTimeField(db_default=Now())
    reason = models.TextField(max_length=REASON_LIMIT, blank=True)

    class Meta:
        abstract = True
        default_permissions = ()
        ordering = ["entry_id", "revision"]
        constraints = [
            models.UniqueConstraint(fields=["entry", "revision"], name="io_%(class)s_once"),
            models.CheckConstraint(
                condition=Q(recorded_by_name__regex=r"\S")
                & (
                    Q(revision=1, supersedes=None, reason="")
                    | Q(revision__gt=1, supersedes__isnull=False, reason__regex=r"\S")
                ),
                name="io_%(class)s_author",
            ),
        ]


class Receipt(Revision):
    """The receiving staff member and time are distinct from the recorder and clock.

    The route is the one at recording, including when resolving a former
    patient's entry by void. Only the receiving facts are copied on a void.
    """

    entry = models.ForeignKey(Entry, on_delete=models.PROTECT, related_name="receipts")
    kind = models.CharField(max_length=8, choices=Kind)
    received_at = models.DateTimeField()
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    received_by_name = models.CharField(max_length=320)
    case_received_at = models.DateTimeField()
    voided = models.BooleanField(default=False)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="+")
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, related_name="+", null=True
    )
    boundary = models.ForeignKey(
        "cases.CaseCorrection", on_delete=models.PROTECT, related_name="+", null=True
    )
    assignment = models.ForeignKey(
        "signout.Assignment", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta(Revision.Meta):
        indexes = [models.Index(fields=["received_at", "entry"], name="io_receipt_month")]
        constraints = [
            *Revision.Meta.constraints,
            models.CheckConstraint(
                condition=Q(
                    kind__in=Kind.values,
                    received_by_name__regex=r"\S",
                    received_at__lte=models.F("recorded_at"),
                )
                & (
                    Q(voided=False, received_at__gte=models.F("case_received_at"))
                    | Q(voided=True, revision__gt=1)
                ),
                name="io_receipt_facts",
            ),
        ]


class Result(Revision):
    """The call holds the exact communication, including the actual report time."""

    entry = models.ForeignKey(Entry, on_delete=models.PROTECT, related_name="results")
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="+")
    call = models.ForeignKey("reports.CallEntry", on_delete=models.PROTECT, related_name="+")
    assignment = models.ForeignKey("signout.Assignment", on_delete=models.PROTECT, related_name="+")
    preliminary = models.TextField(max_length=PRELIMINARY_LIMIT)
    deferred = models.BooleanField()
    material_count = models.PositiveIntegerField()

    class Meta(Revision.Meta):
        constraints = [
            *Revision.Meta.constraints,
            models.CheckConstraint(condition=Q(preliminary__regex=r"\S"), name="io_report_text"),
        ]


class Material(models.Model):
    result = models.ForeignKey(Result, on_delete=models.PROTECT, related_name="materials")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(block=None, slide__isnull=False) | Q(block__isnull=False, slide=None),
                name="io_material_one_item",
            ),
            models.UniqueConstraint(fields=["result", "block"], name="io_material_block_once"),
            models.UniqueConstraint(fields=["result", "slide"], name="io_material_slide_once"),
        ]


class Correlation(Revision):
    """The covering draft as reviewed, or the recorded rejection when there is no draft."""

    entry = models.ForeignKey(Entry, on_delete=models.PROTECT, related_name="correlations")
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="+")
    result = models.ForeignKey(Result, on_delete=models.PROTECT, related_name="+")
    diagnosis_revision = models.ForeignKey(
        "signout.DiagnosisRevision", on_delete=models.PROTECT, related_name="+", null=True
    )
    assignment = models.ForeignKey("signout.Assignment", on_delete=models.PROTECT, related_name="+")
    outcome = models.CharField(max_length=12, choices=Outcome)
    evidence = models.JSONField()
    recorded_by_has_name = models.BooleanField()

    class Meta(Revision.Meta):
        constraints = [
            *Revision.Meta.constraints,
            models.CheckConstraint(
                condition=Q(outcome__in=Outcome.values)
                & (Q(diagnosis_revision__isnull=False) | Q(outcome=Outcome.DEFERRED)),
                name="io_review_outcome",
            ),
        ]
