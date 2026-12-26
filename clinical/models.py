"""The tests ordered on the specimens of clinical cases.

A ClinicalOrder asks for one test from the clinical test catalog on one specimen (a part of a
clinical case). It keeps the version of the test it was ordered at, so it reads as the test was
then, whatever changes in the catalog later. A specimen has at most one open order of a test. An
order never changes: a wrong one is cancelled with a reason and kept, and another is placed
(migration 0002).

Everything is written by clinical.services, which audits it.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

REASON_MAX = 1000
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
