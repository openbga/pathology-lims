"""The clinical test catalog: sections, specimen types, units, and tests with their result fields.

Sections, specimen types and units are reference lists like the others (catalog.models): a code
that never changes, and retirement instead of deletion. A unit's symbol is fixed too, because a
result means what its unit says.

A test and its result fields are the stable records that an order and a result will point at.
Every saved change to what a test is (its own details or its active fields) freezes the next
ClinicalTestVersion (catalog.clinical_tests), so work recorded against a version keeps reading
what the test was then. The database refuses a change to a version, and a change to a test that
does not come with its version (migration 0012).
"""

import unicodedata

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from .models import (
    CODE_MAX,
    POSITION_MAX,
    _active_name,
    _code_field,
    _code_format,
    _position_field,
    code_format,
)

DECIMALS_MAX = 6
CHOICES_MAX = 50
CHOICE_LENGTH_MAX = 80
NOT_BLANK = r"\S"
# Zero width non-joiner and joiner: the spelling of some languages needs them in a name.
JOINERS = "\u200c\u200d"


def without_joiners(value):
    return value.translate(dict.fromkeys(map(ord, JOINERS)))


def one_printed_line(value):
    """Refuse text a printed line cannot hold: control and formatting characters (a tab, a
    zero-width space) and line or paragraph separators. Signs such as µ and ³ are kept as typed."""
    if any(unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp") for char in value):
        raise ValidationError(
            "Remove line breaks, tabs and other characters that do not print.", code="unprinted"
        )


class ClinicalSection(models.Model):
    """A part of the laboratory that performs clinical tests (chemistry, hematology), under the
    laboratory's own name."""

    code = _code_field("clinical section", "CHEM or HEME")
    name = models.CharField(max_length=80, help_text="The name staff see, for example Chemistry.")
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            _active_name("clinicalsection", "clinical section"),
            _code_format("clinicalsection", "clinical section"),
        ]

    def __str__(self):
        return self.name


class SpecimenType(models.Model):
    """What a clinical test is performed on, with the container it arrives in."""

    code = _code_field("specimen type", "SERUM or WB-EDTA")
    name = models.CharField(max_length=80, help_text="The name staff see, for example Serum.")
    container = models.CharField(
        max_length=80,
        blank=True,
        help_text="Optional. What the specimen arrives in, for example Red-top tube.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            _active_name("specimentype", "specimen type"),
            _code_format("specimentype", "specimen type"),
        ]

    def __str__(self):
        return self.name


class Unit(models.Model):
    """A unit of numeric results. Its symbol is unique among active units as written, so mg and Mg
    are two units, and a unit saved with the wrong code can be retired and added again."""

    code = _code_field("unit", "MMOL-L")
    name = models.CharField(
        max_length=80, help_text="The unit in words, for example Millimoles per liter."
    )
    symbol = models.CharField(
        max_length=40,
        validators=[one_printed_line],
        help_text="Shown with results exactly as written here, for example mmol/L. It never "
        "changes once saved.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            _active_name("unit", "unit"),
            _code_format("unit", "unit"),
            models.UniqueConstraint(
                fields=["symbol"],
                condition=Q(is_active=True),
                name="unit_active_symbol",
                violation_error_code="unique",
                violation_error_message="Another active unit already has this symbol.",
            ),
            models.CheckConstraint(condition=Q(symbol__regex=NOT_BLANK), name="unit_symbol_given"),
        ]

    def __str__(self):
        return f"{self.symbol} ({self.name})"


class ClinicalTest(models.Model):
    """A test a clinical section performs, on the specimen types it accepts."""

    code = _code_field("clinical test", "GLU")
    name = models.CharField(max_length=120, help_text="The name staff see, for example Glucose.")
    section = models.ForeignKey(
        ClinicalSection,
        on_delete=models.PROTECT,
        related_name="tests",
        help_text="The section that performs the test.",
    )
    specimen_types = models.ManyToManyField(
        SpecimenType,
        related_name="tests",
        verbose_name="Specimen types",
        help_text="Every specimen type the test can be performed on.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            _active_name("clinicaltest", "clinical test"),
            _code_format("clinicaltest", "clinical test"),
        ]

    def __str__(self):
        return self.name


class ResultKind(models.TextChoices):
    """What a field's result is."""

    NUMERIC = "numeric", "Number"
    CHOICE = "choice", "Choice from a list"
    TEXT = "text", "Text"


class ResultField(models.Model):
    """One line of a test's result. Its test, code and kind never change once saved, so it is the
    same field in every version of its test."""

    test = models.ForeignKey(ClinicalTest, on_delete=models.PROTECT, related_name="fields")
    code = models.CharField(
        max_length=CODE_MAX,
        validators=[code_format],
        help_text="A short code, unique within the test, for example WBC. Letters are saved as "
        "capitals. It never changes once saved.",
    )
    name = models.CharField(
        max_length=80, help_text="The name of the line, for example White blood cells."
    )
    kind = models.CharField(
        "Result type",
        max_length=10,
        choices=ResultKind.choices,
        help_text="What staff record. It never changes once saved.",
    )
    unit = models.ForeignKey(
        Unit,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Numbers only. Leave empty for a number without a unit, such as a ratio.",
    )
    decimals = models.PositiveSmallIntegerField(
        "Decimal places",
        null=True,
        blank=True,
        help_text=f"Numbers only. How many decimal places are reported, 0 to {DECIMALS_MAX}.",
    )
    choices = models.JSONField(default=list, blank=True)
    position = _position_field()
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["test", "position", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["test", "code"],
                name="resultfield_test_code",
                violation_error_message="Another result field of this test already uses this code.",
            ),
            models.UniqueConstraint(
                F("test"),
                Lower("name"),
                condition=Q(is_active=True),
                name="resultfield_active_name",
                violation_error_message="Another active result field of this test has this name.",
            ),
            _code_format("resultfield", "result field"),
            models.CheckConstraint(
                condition=Q(position__lte=POSITION_MAX), name="resultfield_position"
            ),
            models.CheckConstraint(
                condition=Q(
                    kind=ResultKind.NUMERIC,
                    decimals__isnull=False,
                    decimals__lte=DECIMALS_MAX,
                    choices=[],
                )
                | (
                    Q(kind=ResultKind.CHOICE, unit__isnull=True, decimals__isnull=True)
                    & ~Q(choices=[])
                )
                | Q(kind=ResultKind.TEXT, unit__isnull=True, decimals__isnull=True, choices=[]),
                name="resultfield_kind_details",
                violation_error_message="Check the details for this result type.",
            ),
        ]

    def __str__(self):
        return self.name


class ClinicalTestVersion(models.Model):
    """A test and its active result fields after one saved change, frozen as JSON
    (catalog.clinical_tests.content, format `pl.clinical-test/1`) with its SHA-256. Numbered from
    1 for each test."""

    test = models.ForeignKey(ClinicalTest, on_delete=models.PROTECT, related_name="versions")
    sequence = models.PositiveIntegerField()
    data = models.JSONField()
    data_sha256 = models.CharField(max_length=64)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()
        ordering = ["test", "-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["test", "sequence"], name="clinicaltestversion_once"),
            models.CheckConstraint(condition=Q(sequence__gte=1), name="clinicaltestversion_first"),
        ]

    def __str__(self):
        return f"{self.data.get('test', {}).get('code', '')} version {self.sequence}"
