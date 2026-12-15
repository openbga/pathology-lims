"""Outside returns and their corrections. A void retains the original send and its roster."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

CARRIER_MAX = 160
REASON_MAX = 1000


class ReturnAction(models.TextChoices):
    RETURNED = "returned", "Returned"
    CORRECTED = "corrected", "Return details corrected"
    VOIDED = "voided", "Return voided"


class ReturnBatch(models.Model):
    """One destination explicitly confirmed for the referring organization on this source."""

    source = models.ForeignKey("SourceRevision", on_delete=models.PROTECT, related_name="returns")
    confirmed_client = models.ForeignKey(
        "clients.Client", on_delete=models.PROTECT, related_name="+"
    )
    location_revision = models.ForeignKey(
        "custody.LocationRevision", on_delete=models.PROTECT, related_name="+"
    )
    item_count = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(item_count__gt=0), name="consultations_return_nonempty"
            ),
        ]


class ReturnLine(models.Model):
    """One received item as reviewed, with its own outgoing custody entry."""

    batch = models.ForeignKey(ReturnBatch, on_delete=models.PROTECT, related_name="lines")
    receipt = models.ForeignKey("ReceiptLine", on_delete=models.PROTECT, related_name="returns")
    receipt_revision = models.ForeignKey(
        "ReceiptRevision", on_delete=models.PROTECT, related_name="+"
    )
    sent = models.OneToOneField("custody.CustodyEvent", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("batch", "receipt"), name="consultations_return_item_once"
            ),
        ]


class ReturnRevision(models.Model):
    """One original followed by reasoned corrections, with a void always final."""

    batch = models.ForeignKey(ReturnBatch, on_delete=models.PROTECT, related_name="revisions")
    sequence = models.PositiveIntegerField()
    action = models.CharField(max_length=10, choices=ReturnAction)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(db_default=Now(), editable=False)
    submission_id = models.UUIDField(unique=True)
    returned_on = models.DateField()
    time_zone = models.CharField(max_length=128)
    carrier = models.CharField(max_length=CARRIER_MAX)
    reason = models.CharField(max_length=REASON_MAX, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("batch", "sequence"), name="consultations_return_step_once"
            ),
            models.CheckConstraint(
                condition=Q(sequence=1, action=ReturnAction.RETURNED, reason="")
                | (
                    Q(sequence__gt=1, action__in=(ReturnAction.CORRECTED, ReturnAction.VOIDED))
                    & ~Q(reason="")
                ),
                name="consultations_return_step",
            ),
        ]
