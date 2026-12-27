"""The laboratory's retention rules and the retention holds on cases.

A rule names a kind of item, a period and the event the period starts from, with the source the
laboratory relies on. No rule ships with the software: the laboratory enters its own. Each item of
a case is kept until the latest date its active rules give (retention.dates); a hold on the case
keeps every item of it whatever the date. Rules are retired, never deleted, and keep their kind of
item; a hold is released with its own reason, never removed (migration 0002's triggers).
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from cases.models import NARRATIVE_HELP

SOURCE_MAX = 300
REASON_MAX = 1000
# Upper bounds of a period, by unit: a century in each.
PERIOD_MAX = {"days": 36500, "months": 1200, "years": 100}


class ItemType(models.TextChoices):
    """The kinds of item a rule covers, in the order the case page lists them."""

    REPORT = "report", "Reports"
    REQUISITION = "requisition", "Requisitions"
    HISTOLOGY_SLIDE = "histology_slide", "Histopathology slides"
    CYTOLOGY_SLIDE = "cytology_slide", "Cytology slides"
    BLOCK = "block", "Blocks"
    RESIDUAL_TISSUE = "residual_tissue", "Residual tissue"
    CLINICAL_SPECIMEN = "clinical_specimen", "Clinical specimens"


class StartEvent(models.TextChoices):
    COLLECTION = "collection", "Collection"
    RECEIPT = "receipt", "Receipt in the laboratory"
    REPORT = "report", "Report signed"


class PeriodUnit(models.TextChoices):
    DAYS = "days", "Days"
    MONTHS = "months", "Months"
    YEARS = "years", "Years"


class RetentionRule(models.Model):
    item_type = models.CharField(
        "Item type",
        max_length=20,
        choices=ItemType.choices,
        help_text="The kind of item the rule covers. It never changes once saved.",
    )
    amount = models.PositiveIntegerField("Period")
    unit = models.CharField("Unit", max_length=6, choices=PeriodUnit.choices)
    starts_from = models.CharField(
        "Counted from",
        max_length=10,
        choices=StartEvent.choices,
        help_text="Collection: the collection date on the requisition. Receipt: the day the "
        "specimens reached the laboratory. Report signed: the day the report version was "
        "signed; for material and the requisition, the day the case's first report was signed. "
        "A clinical case has no signed report yet: count clinical specimens from collection or "
        "receipt.",
    )
    source = models.CharField(
        "Source",
        max_length=SOURCE_MAX,
        help_text="The law, regulation, accreditation standard or laboratory policy the period "
        "comes from, as the laboratory cites it.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["item_type", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(item_type__in=ItemType.values),
                name="retentionrule_item_type",
                violation_error_message="Choose an item type from the list.",
            ),
            models.CheckConstraint(
                condition=Q(starts_from__in=StartEvent.values),
                name="retentionrule_starts_from",
                violation_error_message="Choose collection, receipt or report signed.",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=1)
                & (
                    Q(unit=PeriodUnit.DAYS, amount__lte=PERIOD_MAX["days"])
                    | Q(unit=PeriodUnit.MONTHS, amount__lte=PERIOD_MAX["months"])
                    | Q(unit=PeriodUnit.YEARS, amount__lte=PERIOD_MAX["years"])
                ),
                name="retentionrule_period",
                violation_error_message="Give a period from 1 to 100 years, 1,200 months or "
                "36,500 days.",
            ),
            models.CheckConstraint(
                condition=Q(source__regex=r"\S"),
                name="retentionrule_source",
                violation_error_message="Name the source of the period.",
            ),
        ]

    def __str__(self):
        return f"{self.get_item_type_display()}: {self.period}"

    @property
    def period(self):
        """ "10 years from receipt in the laboratory"."""
        unit = self.get_unit_display().lower()
        if self.amount == 1:
            unit = unit[:-1]
        return f"{self.amount} {unit} from {self.get_starts_from_display().lower()}"


class RetentionHold(models.Model):
    """A hold that keeps every item of a case whatever its retain-until date, until a release
    with its own reason. One open hold per case."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="retention_holds")
    reason = models.TextField(max_length=REASON_MAX, help_text=NARRATIVE_HELP)
    placed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    placed_at = models.DateTimeField(default=timezone.now)
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    released_at = models.DateTimeField(null=True)
    release_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        ordering = ["placed_at", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["case"],
                condition=Q(released_at__isnull=True),
                name="retentionhold_one_open",
                violation_error_message="This case is already on a retention hold.",
            ),
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="retentionhold_reason"),
            models.CheckConstraint(
                condition=Q(released_at__isnull=True) | Q(released_at__gte=F("placed_at")),
                name="retentionhold_chronology",
            ),
            models.CheckConstraint(
                condition=(
                    Q(released_at__isnull=True, released_by__isnull=True, release_reason="")
                    | Q(
                        released_at__isnull=False,
                        released_by__isnull=False,
                        release_reason__regex=r"\S",
                    )
                ),
                name="retentionhold_release",
            ),
        ]

    @property
    def is_open(self):
        return self.released_at is None
