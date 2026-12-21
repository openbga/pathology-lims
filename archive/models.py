"""Archive boxes and the filing of signed-out blocks and slides into them, and the loans of blocks
and slides (below).

A box has a permanent code (its label) and a position: room, cabinet and drawer. Moving a box
changes its position, so everything filed in it moves with it. A filing places one block or one
slide in one box. It ends when the item is filed in another box (the new filing names it as
`previous`) or when someone removes it from the box with a reason. Filings are never deleted and
an ended filing never changes again; a box keeps its code (migration 0002's triggers).
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from catalog.models import CODE_MAX, CODE_PATTERN, code_format

PLACE_MAX = 80
REASON_MAX = 1000


class Box(models.Model):
    code = models.CharField(
        "Box code",
        max_length=CODE_MAX,
        validators=[code_format],
        unique=True,
        help_text="The code on the box's label. Letters are saved as capitals. It never changes "
        "once saved.",
        error_messages={"unique": "Another box already uses this code."},
    )
    room = models.CharField("Room", max_length=PLACE_MAX)
    cabinet = models.CharField("Cabinet", max_length=PLACE_MAX)
    drawer = models.CharField("Drawer", max_length=PLACE_MAX, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["code"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN), name="archive_box_code_format"
            ),
            models.CheckConstraint(
                condition=Q(room__regex=r"\S", cabinet__regex=r"\S"),
                name="archive_box_position",
                violation_error_message="Give the room and the cabinet.",
            ),
        ]

    def __str__(self):
        return self.code

    @property
    def position(self):
        """ "Archive room B · Cabinet 4 · Drawer 2": the parts recorded, in order."""
        return position(self.room, self.cabinet, self.drawer)


def position(room, cabinet, drawer):
    return " · ".join(part for part in (room, cabinet, drawer) if part)


class Filing(models.Model):
    box = models.ForeignKey(Box, on_delete=models.PROTECT, related_name="filings")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    # The filing this one ended, when the item was filed here from another box.
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    filed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    filed_at = models.DateTimeField(default=timezone.now)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    ended_at = models.DateTimeField(null=True)
    # Blank when the item was filed in another box; the reason given when it was removed.
    removal_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        ordering = ["filed_at", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(block__isnull=False, slide__isnull=True)
                | Q(block__isnull=True, slide__isnull=False),
                name="archive_filing_one_item",
            ),
            models.UniqueConstraint(
                fields=["block"],
                condition=Q(block__isnull=False, ended_at__isnull=True),
                name="archive_filing_one_open_block",
                violation_error_message="This block is already filed.",
            ),
            models.UniqueConstraint(
                fields=["slide"],
                condition=Q(slide__isnull=False, ended_at__isnull=True),
                name="archive_filing_one_open_slide",
                violation_error_message="This slide is already filed.",
            ),
            models.CheckConstraint(
                condition=Q(ended_at__isnull=True, ended_by__isnull=True, removal_reason="")
                | Q(ended_at__isnull=False, ended_by__isnull=False, ended_at__gte=F("filed_at")),
                name="archive_filing_end",
            ),
        ]
        indexes = [
            models.Index(
                fields=["box", "filed_at"],
                condition=Q(ended_at__isnull=True),
                name="archive_filing_contents",
            )
        ]

    @property
    def is_open(self):
        return self.ended_at is None


# --- Loans and retrievals -----------------------------------------------------------------------
#
# A loan starts as a request to retrieve blocks or slides of one case: who asked, why and by when.
# Recording the loan adds the borrower, the written authorization and the date the material is due
# back; the request can be cancelled with a reason until something is sent. Each block or slide
# scanned out is a LoanItem, ended once when it is scanned back in with its condition. Nothing is
# deleted and what is written once never changes (migration 0004's triggers). The requester and
# the borrower may be people: their names stay out of audit details (archive.loans).

PARTY_MAX = 200


class Condition(models.TextChoices):
    AS_SENT = "as_sent", "As sent"
    DAMAGED = "damaged", "Damaged"
    DEPLETED = "depleted", "Tissue used up"
    OTHER = "other", "Other"


class Loan(models.Model):
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    requester = models.CharField("Requested by", max_length=PARTY_MAX)
    purpose = models.TextField("Purpose", max_length=REASON_MAX)
    needed_by = models.DateField("Needed by")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)
    borrower = models.CharField("Borrower", max_length=PARTY_MAX, blank=True)
    authorization = models.TextField("Written authorization", max_length=REASON_MAX, blank=True)
    due_on = models.DateField("Return by", null=True)
    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    authorized_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    cancelled_at = models.DateTimeField(null=True)
    cancel_reason = models.TextField(max_length=REASON_MAX, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-requested_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(requester__regex=r"\S", purpose__regex=r"\S"),
                name="archive_loan_request",
            ),
            models.CheckConstraint(
                condition=Q(
                    borrower="",
                    authorization="",
                    due_on__isnull=True,
                    authorized_by__isnull=True,
                    authorized_at__isnull=True,
                )
                | Q(
                    borrower__regex=r"\S",
                    authorization__regex=r"\S",
                    due_on__isnull=False,
                    authorized_by__isnull=False,
                    authorized_at__isnull=False,
                    authorized_at__gte=F("requested_at"),
                ),
                name="archive_loan_authorized",
            ),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True, cancelled_by__isnull=True, cancel_reason="")
                | Q(
                    cancelled_at__isnull=False,
                    cancelled_at__gte=F("requested_at"),
                    cancelled_by__isnull=False,
                    cancel_reason__regex=r"\S",
                ),
                name="archive_loan_cancelled",
            ),
        ]
        indexes = [
            models.Index(
                fields=["requested_at"],
                condition=Q(authorized_at__isnull=True, cancelled_at__isnull=True),
                name="archive_loan_requested",
            )
        ]

    def __str__(self):
        return f"Loan {self.pk}"


class LoanItem(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="items")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    sent_at = models.DateTimeField(default=timezone.now)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    returned_at = models.DateTimeField(null=True)
    condition = models.CharField(max_length=10, choices=Condition, blank=True)
    return_note = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        ordering = ["sent_at", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(block__isnull=False, slide__isnull=True)
                | Q(block__isnull=True, slide__isnull=False),
                name="archive_loanitem_one_item",
            ),
            models.UniqueConstraint(
                fields=["block"],
                condition=Q(block__isnull=False, returned_at__isnull=True),
                name="archive_loanitem_one_open_block",
                violation_error_message="This block is already out on loan.",
            ),
            models.UniqueConstraint(
                fields=["slide"],
                condition=Q(slide__isnull=False, returned_at__isnull=True),
                name="archive_loanitem_one_open_slide",
                violation_error_message="This slide is already out on loan.",
            ),
            models.CheckConstraint(
                condition=Q(
                    returned_at__isnull=True,
                    returned_by__isnull=True,
                    condition="",
                    return_note="",
                )
                | Q(
                    returned_at__isnull=False,
                    returned_at__gte=F("sent_at"),
                    returned_by__isnull=False,
                    condition__in=Condition.values,
                )
                & (Q(condition=Condition.AS_SENT) | Q(return_note__regex=r"\S")),
                name="archive_loanitem_return",
            ),
        ]
        indexes = [
            models.Index(
                fields=["loan"], condition=Q(returned_at__isnull=True), name="archive_loanitem_out"
            )
        ]

    @property
    def is_out(self):
        return self.returned_at is None


# --- Disposal -----------------------------------------------------------------------------------
#
# A holder of Can authorize disposal authorizes a batch of blocks and slides past their
# retain-until date (archive.due) with the method of disposal. Each item is a DisposalItem with the
# date it was kept until. Histotechnologists and supervisors then record who carried the disposal
# out and on which day; a batch not yet carried out can be cancelled with a reason, which releases
# its items. Nothing is deleted and what is written once never changes (migration 0006's
# triggers); a disposed item's records stay.

METHOD_MAX = 160


class Disposal(models.Model):
    method = models.CharField("Method", max_length=METHOD_MAX)
    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    authorized_at = models.DateTimeField(default=timezone.now)
    disposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    disposed_on = models.DateField("Disposed of on", null=True)
    recorded_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True
    )
    cancelled_at = models.DateTimeField(null=True)
    cancel_reason = models.TextField(max_length=REASON_MAX, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-authorized_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(method__regex=r"\S"), name="archive_disposal_method"
            ),
            models.CheckConstraint(
                condition=Q(
                    disposed_by__isnull=True, disposed_on__isnull=True, recorded_at__isnull=True
                )
                | Q(
                    disposed_by__isnull=False,
                    disposed_on__isnull=False,
                    recorded_at__gte=F("authorized_at"),
                ),
                name="archive_disposal_carried_out",
            ),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True, cancelled_by__isnull=True, cancel_reason="")
                | Q(
                    cancelled_at__isnull=False,
                    cancelled_at__gte=F("authorized_at"),
                    cancelled_by__isnull=False,
                    cancel_reason__regex=r"\S",
                ),
                name="archive_disposal_cancelled",
            ),
            models.CheckConstraint(
                condition=Q(recorded_at__isnull=True) | Q(cancelled_at__isnull=True),
                name="archive_disposal_one_end",
            ),
        ]

    def __str__(self):
        return f"Disposal {self.pk}"


class DisposalItem(models.Model):
    disposal = models.ForeignKey(Disposal, on_delete=models.PROTECT, related_name="items")
    block = models.ForeignKey(
        "histology.Block", on_delete=models.PROTECT, related_name="+", null=True
    )
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    # The date the item was kept until when the batch was authorized (retention.dates).
    retain_until = models.DateField()
    # True once the batch is cancelled: the item may be authorized again.
    released = models.BooleanField(default=False)

    class Meta:
        ordering = ["pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(block__isnull=False, slide__isnull=True)
                | Q(block__isnull=True, slide__isnull=False),
                name="archive_disposalitem_one_item",
            ),
            models.UniqueConstraint(
                fields=["block"],
                condition=Q(block__isnull=False, released=False),
                name="archive_disposalitem_one_block",
                violation_error_message="This block is already authorized for disposal.",
            ),
            models.UniqueConstraint(
                fields=["slide"],
                condition=Q(slide__isnull=False, released=False),
                name="archive_disposalitem_one_slide",
                violation_error_message="This slide is already authorized for disposal.",
            ),
        ]
