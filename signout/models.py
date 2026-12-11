"""Who reviews a case: its assignments to a pathologist, kept as a chain of stored facts.

A case is assigned to one pathologist at a time. Each assignment (Assignment) records the case,
the pathologist, who assigned it and when, and, from the second on, the assignment it replaces and
the reason. The case's pathologist is the assignment no later one replaces: the chain starts with
one first assignment and each assignment is replaced at most once, so a case has one current
assignment or none (the database keeps the chain whole: migration 0002). A pathologist who took
the case themselves is the one who assigned it (`assigned_by` is the pathologist).

Nothing here is changed or deleted. What an assignment says stays what it said: a pathologist
whose account is deactivated, or who no longer holds the Pathologist role, is still the one the
case was assigned to, by whom and when. signout.selectors decides what the worklist and the
unassigned list show for such a case.

Later items of the sign-out work (a diagnosis drafted for a case, its sign-out, report versions,
addenda and amendments) are records of their own that name the case and the person who made them;
they read the case's current assignment, and add nothing to it.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

MAX_REASON = 1000

REASON_HELP = (
    "Kept as written and shown in the case's assignment history. Do not repeat the patient's name "
    "or identifiers here."
)


class Assignment(models.Model):
    """One assignment of a case to a pathologist."""

    case = models.ForeignKey(
        "cases.Case", on_delete=models.PROTECT, related_name="assignments", editable=False
    )
    # 1 for the case's first assignment, then one more for each that replaces the one before.
    sequence = models.PositiveIntegerField(editable=False)
    pathologist = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="assigned by",
        editable=False,
    )
    assigned_at = models.DateTimeField("Assigned", default=timezone.now, editable=False)
    replaces = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        related_name="replaced_by",
        editable=False,
    )
    reason = models.TextField(blank=True, max_length=MAX_REASON, help_text=REASON_HELP)

    class Meta:
        ordering = ["case", "sequence"]
        constraints = [
            models.UniqueConstraint(fields=["case", "sequence"], name="assignment_sequence_once"),
            models.UniqueConstraint(
                fields=["case"],
                condition=Q(replaces__isnull=True),
                name="assignment_one_first",
            ),
            models.CheckConstraint(
                condition=(Q(sequence=1) & Q(replaces__isnull=True) & Q(reason=""))
                | (Q(sequence__gt=1) & Q(replaces__isnull=False) & Q(reason__regex=r"\S")),
                name="assignment_chain",
                violation_error_message="A case's first assignment has no reason; each later one "
                "replaces the one before, with a reason.",
            ),
            models.CheckConstraint(condition=~Q(replaces=F("pk")), name="assignment_not_itself"),
        ]
        indexes = [
            models.Index(fields=["pathologist", "case"], name="assignment_by_pathologist"),
        ]

    def __str__(self):
        return f"Assignment {self.sequence} of case {self.case_id}"

    @property
    def taken(self):
        """Whether the pathologist took the case themselves."""
        return self.pathologist_id == self.assigned_by_id
