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


# --- Diagnosis drafts ---------------------------------------------------------------------------

DIAGNOSIS_MAX = 4000
MICROSCOPIC_MAX = 10000
COMMENT_MAX = 4000

NARRATIVE_HELP = (
    "Kept as written and shown in the draft's history. Do not repeat the patient's name or "
    "identifiers here."
)


class Diagnosis(models.Model):
    """A draft diagnosis of a case, for one part or several parts together, with an optional
    microscopic description and comment. The case's pathologist writes it and changes it freely
    until sign-out (a later item), and may remove it. Each save keeps a numbered revision
    (DiagnosisRevision): the draft's history. The parts it covers are its current links
    (DiagnosisPart); a part is covered by one draft at a time.

    The rules of a draft, which the database keeps whatever writes the rows (migrations 0004 and
    0005):

    - A draft starts at revision 1; each change takes the next number and is recorded after the
      one before it. Every change (insert, update, removal) is saved, in its transaction, with the
      revision of its new number, which holds what that change left: the texts, who saved it
      (`updated_by`), when (`updated_at`), whether it removed the draft, and the parts its links
      cover just after it, as their letters in letter order. The revisions run from 1 with no gap;
      none is saved before its change.
    - A draft in force covers at least one part. A part is linked and released by changes of its
      draft, at their times (`linked_at`, `released_at`).
    - Removal is the last change: it is the draft's time and author (`removed_at`, `removed_by`),
      it releases every part, its revision names the parts covered until then, and nothing follows
      it.
    """

    case = models.ForeignKey(
        "cases.Case", on_delete=models.PROTECT, related_name="diagnoses", editable=False
    )
    text = models.TextField("Diagnosis", max_length=DIAGNOSIS_MAX, help_text=NARRATIVE_HELP)
    microscopic = models.TextField(
        "Microscopic description", blank=True, max_length=MICROSCOPIC_MAX, help_text=NARRATIVE_HELP
    )
    comment = models.TextField(
        "Comment", blank=True, max_length=COMMENT_MAX, help_text=NARRATIVE_HELP
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    updated_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        ordering = ["case", "pk"]
        verbose_name_plural = "diagnoses"
        constraints = [
            models.CheckConstraint(condition=Q(text__regex=r"\S"), name="diagnosis_has_text"),
            models.CheckConstraint(condition=Q(revision__gte=1), name="diagnosis_revision"),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True)
                | Q(removed_at__isnull=False, removed_by__isnull=False),
                name="diagnosis_removed_whole",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True)
                | Q(removed_at=F("updated_at"), removed_by=F("updated_by")),
                name="diagnosis_removed_by_its_change",
                violation_error_message="A removal is the draft's last change: its time and "
                "author.",
            ),
        ]

    def __str__(self):
        return f"Diagnosis {self.pk} of case {self.case_id}"


class DiagnosisPart(models.Model):
    """A part a draft covers. A link is released (not deleted) when the draft stops covering the
    part or is removed; a part has at most one link in force."""

    diagnosis = models.ForeignKey(
        Diagnosis, on_delete=models.PROTECT, related_name="links", editable=False
    )
    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="diagnosis_links", editable=False
    )
    linked_at = models.DateTimeField(default=timezone.now, editable=False)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["diagnosis", "part"]
        constraints = [
            models.UniqueConstraint(
                fields=["part"],
                condition=Q(released_at__isnull=True),
                name="diagnosis_part_once",
                violation_error_message="Another diagnosis covers this part.",
            ),
        ]


class DiagnosisRevision(models.Model):
    """A draft as one save left it, never changed: its text, microscopic description, comment,
    the parts it covered (letters, in order) and who saved it when. The removal of a draft is a
    revision too (`removed`), naming the parts it released. What a revision must hold is
    Diagnosis's rules."""

    diagnosis = models.ForeignKey(
        Diagnosis, on_delete=models.PROTECT, related_name="revisions", editable=False
    )
    number = models.PositiveIntegerField(editable=False)
    text = models.TextField(editable=False)
    microscopic = models.TextField(blank=True, editable=False)
    comment = models.TextField(blank=True, editable=False)
    # "A, B": every part of a case fits (cases.models.MAX_PARTS, "A, B, ..., ZZ").
    parts = models.TextField(editable=False)
    removed = models.BooleanField(default=False, editable=False)
    saved_at = models.DateTimeField(default=timezone.now, editable=False)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )

    class Meta:
        ordering = ["diagnosis", "number"]
        constraints = [
            models.UniqueConstraint(fields=["diagnosis", "number"], name="diagnosis_revision_once"),
            models.CheckConstraint(condition=Q(number__gte=1), name="diagnosis_revision_number"),
        ]
