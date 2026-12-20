"""Archive boxes and the filing of signed-out blocks and slides into them.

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
