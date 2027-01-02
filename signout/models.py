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
from django.db.models.functions import Cast, Now, NullIf
from django.utils import timezone

from .marker_values import NARRATIVE_MAX, QUANTITY_MAX, REASON_MAX, UNIT_MAX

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

    - A draft starts at revision 1; each change takes the next number. The order of a draft's
      changes is their numbers; their times do not go backwards, and two changes may share one
      time. Every change (insert, update, removal) is saved, in its transaction, with the revision
      of its new number, which holds what that change left: the texts, who saved it
      (`updated_by`), when (`updated_at`), whether it removed the draft, and the parts its links
      cover just after it, as their letters in letter order. The revisions run from 1 with no gap;
      none is saved before its change.
    - The draft's creation is its first revision: `created_at` and `created_by` are revision 1's
      time and author.
    - A draft in force covers at least one part. A part is linked and released by changes of its
      draft: by their numbers (`linked_in`, `released_in`), at their times (`linked_at`,
      `released_at`). The links covering revision N are those linked at or before N and not
      released by then.
    - Removal is the last change: it is the draft's time and author (`removed_at`, `removed_by`),
      it releases every part, its revision names the parts covered until then, and nothing follows
      it.
    - The revisions of all of a case's drafts are numbered once more in the order they were saved
      (DiagnosisRevision.case_sequence, 1, 2, ...): the case's draft history. Their times do not go
      backwards in that order either, and may tie.
    - A part's links, of whichever drafts, follow one another in that history: a part is linked
      again only by a revision later than the one that released its link before, so two links of
      one part never cover it at once. A writer that saves the receiving draft's revision before
      the release's is refused at commit.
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
            # With the check that a change and its revision agree (0005): revision 1 is the
            # creation, by its author at its time.
            models.CheckConstraint(
                condition=Q(revision__gt=1)
                | Q(created_at=F("updated_at"), created_by=F("updated_by")),
                name="diagnosis_created_by_its_first_save",
                violation_error_message="A draft's creation is its first revision: who saved it "
                "and when.",
            ),
        ]

    def __str__(self):
        return f"Diagnosis {self.pk} of case {self.case_id}"


class DiagnosisPart(models.Model):
    """A part a draft covers. A link is released (not deleted) when the draft stops covering the
    part or is removed; a part has at most one link in force. The change of the draft that made
    it and the one that released it are named by their revision numbers (`linked_in`,
    `released_in`), at their times (`linked_at`, `released_at`)."""

    diagnosis = models.ForeignKey(
        Diagnosis, on_delete=models.PROTECT, related_name="links", editable=False
    )
    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="diagnosis_links", editable=False
    )
    linked_in = models.PositiveIntegerField(editable=False)
    linked_at = models.DateTimeField(default=timezone.now, editable=False)
    released_in = models.PositiveIntegerField(null=True, blank=True)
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
            models.CheckConstraint(condition=Q(linked_in__gte=1), name="diagnosis_part_linked_in"),
            models.CheckConstraint(
                condition=Q(released_in__isnull=True, released_at__isnull=True)
                | Q(
                    released_in__isnull=False,
                    released_at__isnull=False,
                    released_in__gt=F("linked_in"),
                ),
                name="diagnosis_part_released_whole",
                violation_error_message="A part is released by a later change of its draft: "
                "its number and time.",
            ),
        ]


class DiagnosisRevision(models.Model):
    """A draft as one save left it, never changed: its text, microscopic description, comment,
    the parts it covered (letters, in order) and who saved it when. The removal of a draft is a
    revision too (`removed`), naming the parts it released. What a revision must hold is
    Diagnosis's rules.

    `case_sequence` places the revision in its case's draft history: the revisions of all the
    case's drafts, 1, 2, ... in the order they were saved, under the case's lock. Saved without
    one (a direct write), the database gives the next number of the case and the draft's case."""

    diagnosis = models.ForeignKey(
        Diagnosis, on_delete=models.PROTECT, related_name="revisions", editable=False
    )
    case = models.ForeignKey(
        "cases.Case", on_delete=models.PROTECT, related_name="+", editable=False
    )
    case_sequence = models.PositiveIntegerField(editable=False)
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
            models.UniqueConstraint(
                fields=["case", "case_sequence"], name="diagnosis_revision_case_order"
            ),
            models.CheckConstraint(
                condition=Q(case_sequence__gte=1), name="diagnosis_revision_case_sequence"
            ),
        ]


class RelationAction(models.TextChoices):
    LINK = "link", "Linked"
    WITHDRAW = "withdraw", "Withdrawn"


class PreviousCaseRelation(models.Model):
    """An attributed link or withdrawal. The patient keys belong to the event's own reading."""

    Action = RelationAction

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    prior = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    prior_patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, related_name="+"
    )
    case_move = models.ForeignKey(
        "cases.CaseCorrection", on_delete=models.PROTECT, related_name="+", null=True
    )
    prior_move = models.ForeignKey(
        "cases.CaseCorrection", on_delete=models.PROTECT, related_name="+", null=True
    )
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    action = models.CharField(max_length=8, choices=RelationAction.choices)
    reason = models.TextField(max_length=MAX_REASON)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField()
    request_ref = models.CharField(max_length=32, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["case", "prior"],
                condition=Q(previous__isnull=True),
                name="previous_case_relation_first",
            ),
            models.CheckConstraint(condition=~Q(case=F("prior")), name="previous_case_distinct"),
            models.CheckConstraint(
                condition=Q(action__in=RelationAction.values), name="previous_case_relation_action"
            ),
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"),
                name="previous_case_relation_reason",
            ),
        ]


def _marker_quantity(field):
    """A numeric value calculated by PostgreSQL from the exact validated text, never rounded."""
    numeric = models.DecimalField(max_digits=18, decimal_places=6)
    return models.GeneratedField(
        expression=Cast(NullIf(field, models.Value("")), numeric),
        output_field=numeric,
        db_persist=True,
        null=True,
    )


class MarkerResultRevision(models.Model):
    """One entry, correction or withdrawal on a checked output.

    An ordinary slide can also have a further-work completion. After sign-out the
    completion alone identifies the output. The latest revision on each output
    supplies its result only while the work remains valid.
    """

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    case_sequence = models.PositiveIntegerField()
    case_revision = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")
    part_revision = models.PositiveIntegerField()
    slide = models.ForeignKey(
        "histology.Slide", on_delete=models.PROTECT, related_name="+", null=True
    )
    completion = models.ForeignKey(
        "further_work.Event", on_delete=models.PROTECT, related_name="+", null=True
    )
    assignment = models.ForeignKey(
        Assignment, on_delete=models.PROTECT, related_name="+", null=True
    )
    target = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, related_name="+", null=True
    )
    output = models.CharField(max_length=128)
    stain_revision = models.ForeignKey(
        "catalog.StainRevision", on_delete=models.PROTECT, related_name="+"
    )
    number = models.PositiveIntegerField()
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="successor", null=True
    )
    choice_revision = models.ForeignKey(
        "catalog.MarkerChoiceRevision", on_delete=models.PROTECT, related_name="+", null=True
    )
    narrative = models.TextField(max_length=NARRATIVE_MAX, blank=True, help_text=NARRATIVE_HELP)
    intensity = models.CharField(max_length=QUANTITY_MAX, blank=True)
    intensity_value = _marker_quantity("intensity")
    intensity_unit = models.CharField(max_length=UNIT_MAX, blank=True)
    proportion = models.CharField(max_length=QUANTITY_MAX, blank=True)
    proportion_value = _marker_quantity("proportion")
    proportion_unit = models.CharField(max_length=UNIT_MAX, blank=True)
    withdrawn = models.BooleanField(default=False)
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=NARRATIVE_HELP)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorder = models.CharField(max_length=301)
    recorded_at = models.DateTimeField(db_default=Now())

    class Meta:
        default_permissions = ()
        verbose_name = "marker result revision"
        constraints = [
            models.UniqueConstraint(fields=["case", "case_sequence"], name="marker_case_sequence"),
            models.UniqueConstraint(fields=["slide", "number"], name="marker_slide_revision"),
            models.UniqueConstraint(
                fields=["completion", "number"], name="marker_completion_revision"
            ),
            models.CheckConstraint(
                condition=Q(slide__isnull=False, assignment__isnull=False, target=None)
                | Q(slide=None, completion__isnull=False, assignment=None, target__isnull=False),
                name="marker_output_mode",
            ),
        ]


# --- Second review before sign-out ---------------------------------------------------------------

QUESTION_MAX = 4000
REPLY_MAX = 4000
CLOSING_MAX = 2000


class SecondReview(models.Model):
    """The case's pathologist asks another pathologist of the laboratory to review one or more
    parts (SecondReviewPart) before sign-out, with a question. The reviewer replies once
    (SecondReviewReply), and the case's pathologist closes the request once (SecondReviewClosure):
    resolved, after a reply, or withdrawn. The draft revisions the question was asked about and
    the reply was given on are kept (SecondReviewRevision). A case is not signed out while one of
    its requests is open (reports.rules).

    Nothing here is changed or deleted: every row is kept as written (migration 0008). Asking
    for a review changes neither the case's assignment nor who may sign it out."""

    case = models.ForeignKey(
        "cases.Case", on_delete=models.PROTECT, related_name="second_reviews", editable=False
    )
    # 1, 2, ... for the case's requests, in the order they were asked under the case lock.
    sequence = models.PositiveIntegerField(editable=False)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    requested_at = models.DateTimeField(editable=False)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    question = models.TextField(max_length=QUESTION_MAX, help_text=NARRATIVE_HELP)

    class Meta:
        default_permissions = ()
        ordering = ["case", "sequence"]
        constraints = [
            models.UniqueConstraint(fields=["case", "sequence"], name="second_review_sequence"),
            models.CheckConstraint(condition=Q(sequence__gte=1), name="second_review_sequence_1"),
            models.CheckConstraint(condition=Q(question__regex=r"\S"), name="second_review_asks"),
            models.CheckConstraint(
                condition=~Q(reviewer=F("requested_by")), name="second_review_another_person"
            ),
        ]
        indexes = [models.Index(fields=["reviewer", "case"], name="second_review_by_reviewer")]

    def __str__(self):
        return f"Second review {self.sequence} of case {self.case_id}"


class SecondReviewPart(models.Model):
    """A part a request asks about."""

    review = models.ForeignKey(
        SecondReview, on_delete=models.PROTECT, related_name="parts", editable=False
    )
    part = models.ForeignKey("cases.Part", on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["review", "part"], name="second_review_part_once")
        ]


class ReviewStage(models.TextChoices):
    ASKED = "asked", "Asked about"
    REPLIED = "replied", "Replied on"


class SecondReviewRevision(models.Model):
    """A draft revision covering a part of the request when it was asked, or when the reviewer
    replied: what the question and the reply were about."""

    Stage = ReviewStage

    review = models.ForeignKey(
        SecondReview, on_delete=models.PROTECT, related_name="revisions", editable=False
    )
    stage = models.CharField(max_length=8, choices=ReviewStage.choices)
    revision = models.ForeignKey(DiagnosisRevision, on_delete=models.PROTECT, related_name="+")

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["review", "stage", "revision"], name="second_review_revision_once"
            ),
            models.CheckConstraint(
                condition=Q(stage__in=ReviewStage.values), name="second_review_revision_stage"
            ),
        ]


class ReviewAgreement(models.TextChoices):
    """Whether the reviewer agreed with the draft. The laboratory decides what makes a discrepancy
    minor or major: the product defines neither. One answer covers the whole request, the most
    serious among the parts the reviewer compared; Opinion only when they compared none."""

    AGREEMENT = "agreement", "Agreement"
    MINOR = "minor", "Minor discrepancy"
    MAJOR = "major", "Major discrepancy"
    OPINION_ONLY = "opinion_only", "Opinion only"


def agreement_text(value):
    """A reply's answer as the pages show it."""
    return ReviewAgreement(value).label if value else "Not recorded"


class SecondReviewReply(models.Model):
    """The reviewer's reply: one per request."""

    Agreement = ReviewAgreement

    review = models.OneToOneField(
        SecondReview, on_delete=models.PROTECT, related_name="reply", editable=False
    )
    replied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    replied_at = models.DateTimeField(editable=False)
    text = models.TextField(max_length=REPLY_MAX, help_text=NARRATIVE_HELP)
    # Null on a reply given before the answer was asked for, or saved by the earlier release during
    # an upgrade (migration 0009). signout.second_review refuses a reply without one.
    agreement = models.CharField(
        "agreement with the draft",
        max_length=12,
        choices=ReviewAgreement.choices,
        null=True,
        editable=False,
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(text__regex=r"\S"), name="second_review_replies"),
            models.CheckConstraint(
                condition=Q(agreement__isnull=True) | Q(agreement__in=ReviewAgreement.values),
                name="second_review_agreement",
            ),
        ]


class ReviewOutcome(models.TextChoices):
    RESOLVED = "resolved", "Resolved"
    WITHDRAWN = "withdrawn", "Withdrawn"


class SecondReviewClosure(models.Model):
    """How the case's pathologist closed a request: how the question was resolved, or why it was
    withdrawn. One per request; a closed request no longer holds the sign-out."""

    Outcome = ReviewOutcome

    review = models.OneToOneField(
        SecondReview, on_delete=models.PROTECT, related_name="closure", editable=False
    )
    outcome = models.CharField(max_length=10, choices=ReviewOutcome.choices)
    note = models.TextField(max_length=CLOSING_MAX, help_text=NARRATIVE_HELP)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    closed_at = models.DateTimeField(editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=ReviewOutcome.values), name="second_review_outcome"
            ),
            models.CheckConstraint(condition=Q(note__regex=r"\S"), name="second_review_closes"),
        ]
