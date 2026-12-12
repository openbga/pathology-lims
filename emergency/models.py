"""Emergency access to a case's patient information (emergency.access, emergency.services).

Each use, its early end and its review are history: the database refuses to change or delete a
row (migration 0002), and refuses an end of a use that has already ended, a review by the person
who used it and a review of a use still in force. Who used it and who reviewed it are kept by
name, username and roles as they stood. reset_demo empties these tables with TRUNCATE, which row
triggers do not see.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

# Bounds of the laboratory's time limit, in minutes (EmergencySettings.minutes).
MIN_MINUTES = 5
MAX_MINUTES = 480
# The laboratory's list of reasons (EmergencySettings.reasons): how many, and how long each.
MAX_REASONS = 12
REASON_MAX = 120
USE_PREFIX = "EA-"


class EmergencyOutcome(models.TextChoices):
    APPROPRIATE = "appropriate", "Appropriate"
    NOT_APPROPRIATE = "not_appropriate", "Not appropriate: follow-up needed"


class EmergencySettings(models.Model):
    """The laboratory's emergency access settings: the time limit of a use, in minutes, the roles
    whose holders are told when a use starts, and the list of reasons a person chooses from. One
    row, written the first time an administrator saves them (or by the demonstration seed, marked
    as demonstration values), never by a migration. No time limit (no row, or `minutes` empty)
    means emergency access cannot be started. `revision` is the stale-edit check of the form and
    the claim the start form carries: what the start page showed (the time limit, the reasons) is
    what the start is decided under."""

    minutes = models.PositiveSmallIntegerField("Time limit", null=True, blank=True)
    notify_roles = models.JSONField("Who is told", default=list, blank=True)
    reasons = models.JSONField("Reasons to choose from", default=list, blank=True)
    is_demonstration = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        verbose_name = "emergency access settings"
        verbose_name_plural = "emergency access settings"
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="emergency_settings_single"),
            models.CheckConstraint(
                condition=Q(minutes__isnull=True)
                | Q(minutes__gte=MIN_MINUTES, minutes__lte=MAX_MINUTES),
                name="emergency_settings_minutes",
            ),
        ]

    def __str__(self):
        return "Emergency access settings"


class EmergencyUse(models.Model):
    """One use of emergency access: a person without "Can view patient information" gave a reason
    and, from `started_at` until `ends_at` (by the database's clock) or until they ended it
    (EmergencyUseEnd), may reveal the patient information on one case. Who it was is kept as it
    stood when they started, and the time limit applied. Written once."""

    id = models.BigAutoField(primary_key=True)
    # By id, as for the access records: a record outlives what it names.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    user_name = models.TextField()
    user_username = models.CharField(max_length=150)
    user_roles = models.CharField(max_length=300)
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="emergency_uses")
    # The case can move. Keep its patient as the start saw it under the case lock. Older uses
    # have no recorded link.
    patient_at_start_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    # The reason chosen from the laboratory's list, as the list read when the use started.
    reason = models.CharField(max_length=REASON_MAX)
    # Narrative, in the person's own words: audited as written; its help says to leave out
    # patient information.
    explanation = models.TextField(max_length=1000)
    minutes = models.PositiveSmallIntegerField()
    # The database's clock at the start of the transaction that recorded it, and the end it gave.
    started_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    is_demonstration = models.BooleanField(default=False)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by emergency.services: no model permission to grant, and no admin.
        default_permissions = ()
        verbose_name = "emergency access use"
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["user", "case", "-ends_at"], name="emergency_use_in_force"),
            models.Index(fields=["started_at"], name="emergency_use_started"),
        ]
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="emergency_use_reason"),
            models.CheckConstraint(
                condition=Q(ends_at__gt=models.F("started_at")), name="emergency_use_ends_later"
            ),
            models.CheckConstraint(
                condition=Q(minutes__gte=MIN_MINUTES, minutes__lte=MAX_MINUTES),
                name="emergency_use_minutes",
            ),
            models.CheckConstraint(condition=~Q(explanation=""), name="emergency_use_explained"),
        ]

    def __str__(self):
        return self.number

    @property
    def number(self):
        return f"{USE_PREFIX}{self.pk:06d}" if self.pk else ""


class EndCause(models.TextChoices):
    PERSON = "person", "Ended by the person"
    AUTHORITY = "authority", "Ended: the account could no longer use emergency access"
    # The case was moved to another patient or cancelled (cases.corrections; services.end_for_case),
    # at the time of that change.
    CASE = "case", "Ended: the case was moved to another patient or cancelled"
    MERGE = "merge", "Ended because a patient merge linked this closed case"


class EmergencyUseEnd(models.Model):
    """A use ended before its time limit: by the person (End emergency access), when its case was
    moved to another patient or cancelled, when a merge linked a closed case, or when a review
    found that the account could no longer use emergency access. From `ended_at` (the
    database's clock when the end was decided, after the use's lock) it gives nothing. Written
    once, only within the use (migration 0002)."""

    use = models.OneToOneField(
        EmergencyUse, on_delete=models.PROTECT, primary_key=True, related_name="end"
    )
    ended_at = models.DateTimeField()
    cause = models.CharField(max_length=12, choices=EndCause, default=EndCause.PERSON)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        default_permissions = ()
        verbose_name = "early end of an emergency access use"
        constraints = [
            models.CheckConstraint(
                condition=Q(cause__in=EndCause.values), name="emergency_use_end_cause"
            ),
        ]

    def __str__(self):
        return f"End of {self.use_id}"


class EmergencyReview(models.Model):
    """The review of one use, recorded once it has ended by someone other than the person who used
    it: the outcome, a note, and who reviewed, by name, username and roles as they stood, and when
    (the database's clock)."""

    use = models.OneToOneField(
        EmergencyUse, on_delete=models.PROTECT, primary_key=True, related_name="review"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    reviewer_name = models.TextField()
    reviewer_username = models.CharField(max_length=150)
    reviewer_roles = models.CharField(max_length=300)
    outcome = models.CharField(max_length=20, choices=EmergencyOutcome.choices)
    # Narrative: audited as written; its help says to leave out patient information.
    note = models.TextField(max_length=2000)
    reviewed_at = models.DateTimeField()
    is_demonstration = models.BooleanField(default=False)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        default_permissions = ()
        verbose_name = "emergency access review"
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=EmergencyOutcome.values), name="emergency_review_outcome"
            ),
            models.CheckConstraint(condition=~Q(note=""), name="emergency_review_noted"),
        ]

    def __str__(self):
        return f"Review of {self.use_id}"
