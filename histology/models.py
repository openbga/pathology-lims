"""Grossing records and the blocks submitted from each specimen part.

A part (cases.Part) is grossed once: its grossing record (Grossing) keeps the gross description as
typed, whether the tissue was submitted entirely, in representative sections or not at all (a
gross examination only), whether tissue is kept, the inking and decalcification notes, and who
grossed it when. The description is corrected afterwards with a reason; who grossed it and when
never change.

Each block (Block) submitted from a part is numbered in the order it is recorded within its part,
from 1, and its identifier is the part's with that number: S26-000123-A1. A block's number is given
once and never changes or repeats: blocks are never deleted, and a block that should not have
been made is withdrawn with a reason and keeps its number. Later records (slides cut from a block,
its label) name the block itself.

The database refuses deleting either record, changing what identifies it (its part, a block's
number), who recorded it when, undoing a withdrawal, and a block whose number is not the next of
its part (migration 0002). Every change goes through histology.services, which audits it.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

NOT_THE_PATIENT = "Do not repeat the patient's name or identifiers here."
NARRATIVE_HELP = f"Kept as written and shown in the change history. {NOT_THE_PATIENT}"


class Submission(models.TextChoices):
    """How much of the part went into blocks."""

    ENTIRE = "entire", "Submitted entirely"
    REPRESENTATIVE = "representative", "Representative sections"
    NONE = "none", "Not submitted (gross examination only)"


class Grossing(models.Model):
    """The grossing of one specimen part."""

    part = models.OneToOneField(
        "cases.Part", on_delete=models.PROTECT, related_name="grossing", editable=False
    )
    description = models.TextField("Gross description", max_length=10000, help_text=NARRATIVE_HELP)
    submission = models.CharField("Submitted", max_length=20, choices=Submission)
    tissue_kept = models.BooleanField(
        "Tissue kept", help_text="Whether tissue that was not submitted is kept."
    )
    inking = models.CharField(
        "Inking",
        max_length=400,
        blank=True,
        help_text=f"Which surfaces or margins were inked, and in which colours. {NOT_THE_PATIENT}",
    )
    decalcification = models.CharField(
        "Decalcification",
        max_length=400,
        blank=True,
        help_text=f"Where tissue was decalcified: the solution and for how long. {NOT_THE_PATIENT}",
    )
    grossed_at = models.DateTimeField("Grossed", default=timezone.now, editable=False)
    grossed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        verbose_name="grossed by",
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(submission__in=Submission.values),
                name="grossing_submission",
                violation_error_message="Choose how the part was submitted from the list.",
            ),
            models.CheckConstraint(
                condition=~Q(description=""),
                name="grossing_description_given",
                violation_error_message="Write the gross description.",
            ),
        ]

    def __str__(self):
        return f"Grossing of part {self.part_id}"


class Block(models.Model):
    """One block (cassette) submitted from a part, numbered in order within it."""

    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="blocks", editable=False
    )
    number = models.PositiveSmallIntegerField(editable=False)
    content_note = models.CharField(
        "What it holds",
        max_length=200,
        help_text="A short note of the tissue in the block, for example tip of ellipse or "
        f"margin at 12 o'clock. {NOT_THE_PATIENT}",
    )
    created_at = models.DateTimeField("Created", default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        verbose_name="created by",
    )
    withdrawn_at = models.DateTimeField("Withdrawn", null=True, blank=True, editable=False)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        editable=False,
        verbose_name="withdrawn by",
    )
    withdrawn_reason = models.TextField(
        "Reason for withdrawing", max_length=1000, blank=True, editable=False
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["part", "number"]
        constraints = [
            models.UniqueConstraint(fields=["part", "number"], name="block_number_once"),
            models.CheckConstraint(condition=Q(number__gte=1), name="block_number_positive"),
            models.CheckConstraint(
                condition=~Q(content_note=""),
                name="block_content_given",
                violation_error_message="Say what the block holds.",
            ),
            models.CheckConstraint(
                # Withdrawn whole: when, by whom and why, or not at all.
                condition=(
                    Q(withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawn_reason="")
                )
                | (
                    Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False)
                    & ~Q(withdrawn_reason="")
                ),
                name="block_withdrawn_whole",
                violation_error_message="A block is withdrawn with who, when and why.",
            ),
        ]

    def __str__(self):
        # The block's place in its part only: whatever prints it names no patient.
        return f"Block {self.number}" if self.number else "New block"

    @property
    def is_withdrawn(self):
        return self.withdrawn_at is not None


def block_code(designator, number):
    """A block's short identifier within its case: the part's letter and the number (A1)."""
    return f"{designator}{number}"


def block_label(case_number, designator, number):
    """A block's identifier: the case number, the part's letter and the number (S26-000123-A1)."""
    return f"{case_number}-{block_code(designator, number)}"


class SlideKind(models.TextChoices):
    """What a slide is: cut from a block, or made from a part directly."""

    INITIAL = "initial", "Initial"
    LEVEL = "level", "Level"
    DEEPER = "deeper", "Deeper"
    RECUT = "recut", "Recut"
    UNSTAINED = "unstained", "Unstained"
    TOUCH = "touch", "Touch preparation"
    SMEAR = "smear", "Smear"


# Kinds of a slide cut from a block, and of one made from a part directly.
BLOCK_KINDS = (
    SlideKind.INITIAL,
    SlideKind.LEVEL,
    SlideKind.DEEPER,
    SlideKind.RECUT,
    SlideKind.UNSTAINED,
)
PART_KINDS = (SlideKind.TOUCH, SlideKind.SMEAR)


class Slide(models.Model):
    """One slide, cut from a block (S26-000123-A1-1) or made from a part directly for a touch or
    smear preparation (S26-000123-A-1), numbered in order within its block, or within its part
    among the part's own preparations. Its number is given once and never changes or repeats."""

    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="slides", editable=False
    )
    block = models.ForeignKey(
        Block,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="slides",
        editable=False,
    )
    number = models.PositiveSmallIntegerField(editable=False)
    kind = models.CharField(max_length=20, choices=SlideKind, editable=False)
    # The stain as the catalog held it when the slide was cut (catalog.selectors.current_revision):
    # a later change of the stain never changes what this slide was made with. None only for an
    # unstained slide.
    stain_revision = models.ForeignKey(
        "catalog.StainRevision",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="slides",
        editable=False,
        verbose_name="stain",
    )
    cut_at = models.DateTimeField("Cut", default=timezone.now, editable=False)
    cut_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        verbose_name="cut by",
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["part", "block", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["block", "number"],
                condition=Q(block__isnull=False),
                name="slide_number_once_in_block",
            ),
            models.UniqueConstraint(
                fields=["part", "number"],
                condition=Q(block__isnull=True),
                name="slide_number_once_in_part",
            ),
            models.CheckConstraint(condition=Q(number__gte=1), name="slide_number_positive"),
            models.CheckConstraint(
                condition=(Q(block__isnull=False) & Q(kind__in=[k.value for k in BLOCK_KINDS]))
                | (Q(block__isnull=True) & Q(kind__in=[k.value for k in PART_KINDS])),
                name="slide_kind_of_its_source",
                violation_error_message="A slide from a block is an initial, level, deeper, recut "
                "or unstained slide; one made from a part is a touch preparation or a smear.",
            ),
            models.CheckConstraint(
                condition=(Q(kind=SlideKind.UNSTAINED) & Q(stain_revision__isnull=True))
                | (~Q(kind=SlideKind.UNSTAINED) & Q(stain_revision__isnull=False)),
                name="slide_stained_unless_unstained",
                violation_error_message="A slide has its stain, unless it is an unstained slide.",
            ),
        ]

    def __str__(self):
        return f"Slide {self.number}" if self.number else "New slide"


def slide_code(designator, block_number, number):
    """A slide's short identifier within its case: A1-1, or A-1 for a part's own preparation."""
    source = designator if block_number is None else f"{designator}{block_number}"
    return f"{source}-{number}"


def slide_label(case_number, designator, block_number, number):
    return f"{case_number}-{slide_code(designator, block_number, number)}"
