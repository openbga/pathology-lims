"""The clinical test catalog: sections, specimen types, units, and tests with their result fields
and reference intervals.

Sections, specimen types and units are reference lists like the others (catalog.models): a code
that never changes, and retirement instead of deletion. A unit's symbol is fixed too, because a
result means what its unit says.

A test and its result fields are the stable records that an order and a result will point at.
Every saved change to what a test is (its own details or its active fields) freezes the next
ClinicalTestVersion (catalog.clinical_tests), so work recorded against a version keeps reading
what the test was then. The database refuses a change to a version, and a change to a test that
does not come with its version (migration 0012).

A reference interval belongs to a numeric result field and never changes: a wrong one is retired
and another added, so a result can always name what it was compared with. It is no part of a test's
version. No two active intervals of a field cover the same sex and age (migration 0013), so there
is never a choice between them.
"""

import unicodedata

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from patients.ages import Age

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
LIMIT_DIGITS = 18  # 12 before the decimal point and DECIMALS_MAX after it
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


def readable_line(value):
    """Refuse text that shows nothing or does not fit one line. Joiners are kept (JOINERS)."""
    plain = without_joiners(value)
    one_printed_line(plain)
    if not plain.strip():
        raise ValidationError("Give text that can be seen.", code="blank")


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


class AgeUnit(models.TextChoices):
    """The units a clinical age is kept in (patients.ages.age_on): days in the first month, months
    under two years, then years."""

    DAYS = "days", "Days"
    MONTHS = "months", "Months"
    YEARS = "years", "Years"


# The whole numbers each unit takes. An age past them is written in the next unit.
AGE_LIMITS = {AgeUnit.DAYS: (0, 30), AgeUnit.MONTHS: (1, 23), AgeUnit.YEARS: (1, 150)}


def _age_given(name):
    """An age is a number its unit takes, or neither is given."""
    whole = Q(**{f"{name}__isnull": True, f"{name}_unit": ""})
    for unit, limits in AGE_LIMITS.items():
        whole |= Q(**{f"{name}__isnull": False, f"{name}__range": limits, f"{name}_unit": unit})
    return whole


def _limit_field(label):
    return models.DecimalField(
        label, max_digits=LIMIT_DIGITS, decimal_places=DECIMALS_MAX, null=True, blank=True
    )


class ReferenceInterval(models.Model):
    """The laboratory's limits for a numeric result field, for every patient or for one sex, an
    age range or both. A result equal to a limit is within them. The range starts at `age_from`
    and ends before `age_under`."""

    result_field = models.ForeignKey(
        ResultField, on_delete=models.PROTECT, related_name="reference_intervals"
    )
    # The field's unit when the interval was added. The field keeps it while an interval is active.
    unit = models.ForeignKey(
        Unit, on_delete=models.PROTECT, null=True, related_name="+", editable=False
    )
    sex = models.ForeignKey(
        "catalog.SexValue", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    age_from = models.PositiveSmallIntegerField("Age from", null=True, blank=True)
    age_from_unit = models.CharField("Age from unit", max_length=6, choices=AgeUnit, blank=True)
    age_under = models.PositiveSmallIntegerField("Age under", null=True, blank=True)
    age_under_unit = models.CharField("Age under unit", max_length=6, choices=AgeUnit, blank=True)
    low = _limit_field("Lower limit")
    high = _limit_field("Upper limit")
    source = models.CharField(
        max_length=200,
        validators=[readable_line],
        help_text="Where the limits come from, for example the laboratory's own study or the "
        "manufacturer's insert.",
    )
    is_active = models.BooleanField("Active", default=True, editable=False)

    class Meta:
        default_permissions = ()
        ordering = ["result_field", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(low__isnull=False) | Q(high__isnull=False),
                name="referenceinterval_has_limit",
            ),
            models.CheckConstraint(
                condition=Q(low__isnull=True) | Q(high__isnull=True) | Q(low__lte=F("high")),
                name="referenceinterval_limits_in_order",
            ),
            models.CheckConstraint(
                condition=_age_given("age_from"), name="referenceinterval_age_from"
            ),
            models.CheckConstraint(
                condition=_age_given("age_under"), name="referenceinterval_age_under"
            ),
            models.CheckConstraint(
                condition=Q(source__regex=NOT_BLANK), name="referenceinterval_source_given"
            ),
        ]

    def __str__(self):
        return f"{self.applies_to}: {self.limits}"

    @property
    def ages(self):
        """The age range in words, or "" for every age."""
        low = self.age_from is not None and str(Age(self.age_from, self.age_from_unit))
        under = self.age_under is not None and str(Age(self.age_under, self.age_under_unit))
        if low and under:
            return f"{low} to under {under}"
        return f"{low} and over" if low else f"under {under}" if under else ""

    @property
    def applies_to(self):
        if self.sex_id is None:
            ages = self.ages or "every patient"
            return ages[0].upper() + ages[1:]
        return f"{self.sex.name}, {self.ages}" if self.ages else self.sex.name

    def shown(self, limit):
        """A limit with the field's decimal places, or with more when it was given more."""
        given = -limit.normalize().as_tuple().exponent
        return f"{limit:.{max(given, self.result_field.decimals)}f}"

    @property
    def limits(self):
        unit = f" {self.unit.symbol}" if self.unit_id else ""
        if self.high is None:
            return f"{self.shown(self.low)}{unit} or above"
        if self.low is None:
            return f"Up to {self.shown(self.high)}{unit}"
        return f"{self.shown(self.low)} to {self.shown(self.high)}{unit}"
