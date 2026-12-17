"""A layout's successive settings and the individual labels a PDF issued.

Both tables are append-only. A container issue names the part once and counts one page for
each container it arrived in. A cassette or slide issue names one block or slide. Never keep
the rendered file or the patient's name here.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class LabelKind(models.TextChoices):
    CONTAINER = "container", "Container"
    CASSETTE = "cassette", "Cassette"
    SLIDE = "slide", "Slide"


class Barcode(models.TextChoices):
    QR = "qr", "QR code"
    CODE128 = "code128", "Code 128"


class LabelLayout(models.Model):
    """The highest revision of a kind is its current layout. Zero means not set yet."""

    kind = models.CharField(max_length=10, choices=LabelKind)
    revision = models.PositiveIntegerField(default=0)
    width_mm = models.DecimalField(
        "Width (mm)",
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    height_mm = models.DecimalField(
        "Height (mm)",
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    barcode = models.CharField(max_length=10, choices=Barcode, default=Barcode.QR)
    include_name = models.BooleanField("Print the patient's name", default=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    is_demonstration = models.BooleanField(default=False)
    reason = models.TextField(max_length=1000)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["kind", "revision"], name="label_layout_revision"),
            models.CheckConstraint(
                condition=Q(
                    kind__in=LabelKind.values,
                    barcode__in=Barcode.values,
                    width_mm__gt=0,
                    height_mm__gt=0,
                    revision__gt=0,
                    reason__regex=r"\S",
                ),
                name="label_layout_complete",
            ),
        ]

    @property
    def stock(self):
        if self.width_mm is None or self.height_mm is None:
            return "Not set"
        return f"{self.width_mm.normalize():f} × {self.height_mm.normalize():f} mm"

    def __str__(self):
        return f"{self.get_kind_display()} · {self.stock}"


class LabelIssue(models.Model):
    """One issuance of this item, counted across layout revisions."""

    layout = models.ForeignKey(LabelLayout, on_delete=models.PROTECT, related_name="issues")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, null=True, related_name="+")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, null=True, related_name="+"
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, null=True, related_name="+"
    )
    identifier = models.CharField(max_length=60)
    ordinal = models.PositiveIntegerField()
    pages = models.PositiveSmallIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    issued_at = models.DateTimeField(default=timezone.now)
    reason = models.TextField(max_length=1000, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["part", "ordinal"], name="label_part_issue_once"),
            models.UniqueConstraint(fields=["block", "ordinal"], name="label_block_issue_once"),
            models.UniqueConstraint(fields=["slide", "ordinal"], name="label_slide_issue_once"),
            models.CheckConstraint(
                condition=Q(part__isnull=False, block=None, slide=None, pages__gt=0)
                | Q(part=None, block__isnull=False, slide=None, pages=1)
                | Q(part=None, block=None, slide__isnull=False, pages=1),
                name="label_one_item",
            ),
            models.CheckConstraint(
                condition=Q(ordinal=1) | Q(ordinal__gt=1, reason__regex=r"\S"),
                name="label_reprint_reason",
            ),
        ]

    def __str__(self):
        return f"{self.identifier} · {self.ordinal}"
