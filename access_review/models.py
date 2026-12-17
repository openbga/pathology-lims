"""The workspace's own history. Findings and their evidence live once, in the sign-off."""

from django.db import models
from django.db.models.functions import Now

MAX_TEXT = 4000
MAX_EVIDENCE = 16000


class WorkspaceVisit(models.Model):
    """One response, recorded with the response's other access records (core.access.keep)."""

    account_id = models.BigIntegerField()
    occurred_at = models.DateTimeField(db_default=Now())
    request_ref = models.CharField(max_length=32, blank=True)
    page = models.CharField(max_length=32)
    scope = models.JSONField()
    rows = models.PositiveSmallIntegerField()

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=["account_id", "-occurred_at"], name="review_visits")]


class Finding(models.Model):
    """One signed selection, identified by the form's single-use submission key."""

    submission = models.UUIDField(unique=True)
    signature = models.OneToOneField("core.SignOff", on_delete=models.PROTECT, related_name="+")
    rows = models.PositiveSmallIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rows__range=(1, 100)), name="review_bounded_selection"
            )
        ]

    @property
    def number(self):
        return f"AR-{self.pk:06d}"
