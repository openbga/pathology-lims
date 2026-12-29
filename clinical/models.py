"""The tests ordered on the specimens of clinical cases, and their results.

A ClinicalOrder asks for one test from the clinical test catalog on one specimen (a part of a
clinical case). It keeps the version of the test it was ordered at, so it reads as the test was
then, whatever changes in the catalog later. A specimen has at most one open order of a test. An
order never changes: a wrong one is cancelled with a reason and kept, and another is placed
(migration 0002).

A ClinicalResult is one recording of an order's whole result: a ClinicalResultValue for every
result field of the version the test was ordered at. It never changes either. A correction is the
order's next result, with a reason, and the earlier ones are kept (migration 0004). A number can
be a limit the result is below or above, and a field with no result says why instead (migration
0008).

A ClinicalResultReview says that someone other than the person who recorded a result reviewed
it. It belongs to that one result, so a correction waits for a review of its own (migration
0006).

A ClinicalResultReturn says that someone who reviews results asked for one to be checked again, and
why. It is answered once: by the order's next result, or on the row itself by someone who checked
the result and confirmed it unchanged (migration 0010).

Everything is written by clinical.services, clinical.results and clinical.reviews, which audit
it.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from catalog.clinical_models import DECIMALS_MAX, LIMIT_DIGITS

REASON_MAX = 1000
TEXT_MAX = 1000
ALREADY_ORDERED = "This specimen already has an open order of this test."


class ClinicalOrder(models.Model):
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="clinical_orders")
    # The version's own test, kept here for the rule that a specimen has one open order of it.
    test = models.ForeignKey("catalog.ClinicalTest", on_delete=models.PROTECT, related_name="+")
    test_version = models.ForeignKey(
        "catalog.ClinicalTestVersion", on_delete=models.PROTECT, related_name="+"
    )
    ordered_at = models.DateTimeField(default=timezone.now)
    ordered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    cancelled_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    cancel_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        # Written only by clinical.services: no model permission to grant, and no admin.
        default_permissions = ()
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["part", "test"],
                condition=Q(cancelled_at__isnull=True),
                name="clinical_order_one_open",
                violation_error_message=ALREADY_ORDERED,
            ),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True, cancelled_by__isnull=True, cancel_reason="")
                | Q(
                    cancelled_at__isnull=False,
                    cancelled_at__gte=F("ordered_at"),
                    cancelled_by__isnull=False,
                    cancel_reason__regex=r"\S",
                ),
                name="clinical_order_cancelled_whole",
            ),
        ]

    def __str__(self):
        return f"Clinical test order {self.pk}"

    @property
    def ordered(self):
        """The test as it was ordered (catalog.clinical_tests.content)."""
        return self.test_version.data["test"]


class ClinicalResult(models.Model):
    """An order's result as one person recorded it. The one with the highest sequence stands."""

    order = models.ForeignKey(ClinicalOrder, on_delete=models.PROTECT, related_name="results")
    sequence = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Why the result before this one was corrected; empty on the first.
    reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["order", "sequence"]
        constraints = [
            models.UniqueConstraint(fields=["order", "sequence"], name="clinical_result_once"),
            models.CheckConstraint(
                condition=Q(sequence=1, reason="") | Q(sequence__gt=1, reason__regex=r"\S"),
                name="clinical_result_correction_reason",
            ),
        ]

    def __str__(self):
        return f"Clinical result {self.pk}"

    @property
    def waiting_return(self):
        """The return nobody confirmed. A later result of the order answers it too: ask this of
        the latest one."""
        return next((row for row in self.returns.all() if row.confirmed_at is None), None)

    @property
    def steps(self):
        """How many times this result was returned or confirmed. A form carries the number, so
        nobody acts on a return or an answer they have not seen."""
        return sum(1 if row.confirmed_at is None else 2 for row in self.returns.all())

    @property
    def changed_at(self):
        """When it was recorded, or last returned or confirmed: whatever follows is no earlier."""
        times = [(row.confirmed_at or row.returned_at) for row in self.returns.all()]
        return max([self.recorded_at, *times])

    def confirmed_by(self, user):
        return any(row.confirmed_by_id == user.pk for row in self.returns.all())


class Comparator(models.TextChoices):
    """How a result stands to the number written with it, when it is not that number."""

    BELOW = "<", "Less than"
    ABOVE = ">", "More than"


class ClinicalResultValue(models.Model):
    """What a result says for one field of the test: a number, or the choice or text as written. An
    empty text says nothing was written. A result below or above a limit has no number: it holds the
    comparator and the limit as `bound`, so whatever reads only `number` never takes a limit for a
    value. `not_given` is why the field has no result, and then it holds nothing else."""

    result = models.ForeignKey(ClinicalResult, on_delete=models.PROTECT, related_name="values")
    field = models.ForeignKey("catalog.ResultField", on_delete=models.PROTECT, related_name="+")
    number = models.DecimalField(max_digits=LIMIT_DIGITS, decimal_places=DECIMALS_MAX, null=True)
    comparator = models.CharField(
        max_length=1, choices=Comparator.choices, blank=True, default="", db_default=""
    )
    bound = models.DecimalField(max_digits=LIMIT_DIGITS, decimal_places=DECIMALS_MAX, null=True)
    text = models.TextField(max_length=TEXT_MAX, blank=True)
    not_given = models.TextField(max_length=REASON_MAX, blank=True, default="", db_default="")

    class Meta:
        default_permissions = ()
        ordering = ["result", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["result", "field"], name="clinical_value_once"),
            models.CheckConstraint(
                condition=Q(number__isnull=True) | Q(text=""), name="clinical_value_one_kind"
            ),
            models.CheckConstraint(
                condition=Q(comparator="", bound__isnull=True)
                | Q(
                    comparator__in=Comparator.values,
                    bound__isnull=False,
                    number__isnull=True,
                    text="",
                ),
                name="clinical_value_comparator",
            ),
            models.CheckConstraint(
                condition=Q(not_given="")
                | Q(not_given__regex=r"\S", number__isnull=True, bound__isnull=True, text=""),
                name="clinical_value_not_given",
            ),
        ]

    def __str__(self):
        return f"Clinical result value {self.pk}"


class ClinicalResultReview(models.Model):
    """One person's review of a result another person recorded. Written once, never changed."""

    result = models.OneToOneField(ClinicalResult, on_delete=models.PROTECT, related_name="review")
    reviewed_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()

    def __str__(self):
        return f"Review of clinical result {self.result_id}"


class ClinicalResultReturn(models.Model):
    """A result that someone who reviews results sent back to be checked, and who confirmed it
    unchanged, if anyone did. Neither part changes once written."""

    result = models.ForeignKey(ClinicalResult, on_delete=models.PROTECT, related_name="returns")
    returned_at = models.DateTimeField(default=timezone.now)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField(max_length=REASON_MAX)
    confirmed_at = models.DateTimeField(null=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    confirm_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["result", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["result"],
                condition=Q(confirmed_at__isnull=True),
                name="clinical_return_one_waiting",
            ),
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="clinical_return_reason"),
            models.CheckConstraint(
                condition=Q(confirmed_at__isnull=True, confirmed_by__isnull=True, confirm_reason="")
                | Q(
                    confirmed_at__isnull=False,
                    confirmed_at__gte=F("returned_at"),
                    confirmed_by__isnull=False,
                    confirm_reason__regex=r"\S",
                ),
                name="clinical_return_confirmed_whole",
            ),
            models.CheckConstraint(
                condition=Q(confirmed_by__isnull=True) | ~Q(confirmed_by=F("returned_by")),
                name="clinical_return_confirmed_by_another",
            ),
        ]

    def __str__(self):
        return f"Return of clinical result {self.result_id}"
