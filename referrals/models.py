"""One register entry per outside place, with the exact identity reviewed at each edit."""

from django.conf import settings
from django.db import models
from django.db.models import Q

from catalog.models import CODE_HELP, CODE_MAX, CODE_PATTERN, code_format

from .dispatch_models import Dispatch as Dispatch
from .dispatch_models import DispatchAction as DispatchAction
from .dispatch_models import DispatchLine as DispatchLine
from .dispatch_models import DispatchRevision as DispatchRevision
from .dispatch_models import ReturnAttempt as ReturnAttempt
from .dispatch_models import ReturnOutcome as ReturnOutcome
from .dispatch_models import dispatch_number as dispatch_number
from .source_models import Source as Source
from .source_models import SourceLocation as SourceLocation
from .source_models import SourceReview as SourceReview
from .source_models import SourceWithdrawal as SourceWithdrawal
from .source_models import WaitStop as WaitStop


class Laboratory(models.Model):
    code = models.CharField(
        max_length=CODE_MAX,
        validators=[code_format],
        unique=True,
        help_text=CODE_HELP,
        error_messages={"unique": "Another referral laboratory already uses this code."},
    )
    name = models.CharField(max_length=160)
    address = models.CharField(
        max_length=1000,
        help_text="Include the state, province or region where applicable, and the country.",
    )
    location = models.OneToOneField(
        "custody.Location",
        on_delete=models.PROTECT,
        related_name="referral_laboratory",
        error_messages={"unique": "This location already has a referral laboratory."},
    )
    location_revision = models.ForeignKey(
        "custody.LocationRevision", on_delete=models.PROTECT, related_name="+"
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1, editable=False)

    class Meta:
        default_permissions = ()
        ordering = ("name", "code")
        constraints = [
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN, name__regex=r"\S", address__regex=r"\S"),
                name="referrals_laboratory_values",
            )
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"

    @property
    def needs_review(self):
        return self.location_revision.revision != self.location.revision


class LaboratoryRevision(models.Model):
    """The laboratory and address as recorded, even if either register changes later."""

    laboratory = models.ForeignKey(Laboratory, on_delete=models.PROTECT, related_name="revisions")
    revision = models.PositiveIntegerField()
    code = models.CharField(max_length=CODE_MAX)
    name = models.CharField(max_length=160)
    address = models.CharField(max_length=1000)
    location_revision = models.ForeignKey(
        "custody.LocationRevision", on_delete=models.PROTECT, related_name="+"
    )
    is_active = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()
    reason = models.CharField(max_length=1000, blank=True)
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()
        ordering = ("laboratory_id", "-revision")
        constraints = [
            models.UniqueConstraint(
                fields=("laboratory", "revision"), name="referrals_one_laboratory_revision"
            )
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"
