"""Requisition history. A hold ends only with its own decision. Nothing is overwritten."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from cases.models import NARRATIVE_HELP
from catalog.models import CODE_HELP, CODE_MAX, CODE_PATTERN, code_format

NOTE_LIMIT = 2000
REPORT_LIMIT = 2000


class DeficiencyReason(models.Model):
    """The supervisor's list. A case keeps the wording chosen at the time."""

    code = models.CharField(
        max_length=CODE_MAX, unique=True, validators=[code_format], help_text=CODE_HELP
    )
    name = models.CharField(
        max_length=120,
        help_text="Clients can see this wording. Leave out names and identifying details.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="deficiency_reason_active_name",
                violation_error_message="An active deficiency reason already has this name.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN), name="deficiency_reason_code"
            ),
        ]

    def __str__(self):
        return self.name


class Deficiency(models.Model):
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="deficiencies")
    part = models.ForeignKey(
        "cases.Part", on_delete=models.PROTECT, related_name="deficiencies", null=True, blank=True
    )
    reason = models.ForeignKey(DeficiencyReason, on_delete=models.PROTECT)
    reason_name = models.CharField(max_length=120)
    reason_revision = models.PositiveIntegerField()
    note = models.TextField(max_length=NOTE_LIMIT, help_text=NARRATIVE_HELP)
    holding = models.BooleanField()
    specimen_failure = models.BooleanField()
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    raised_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["raised_at", "pk"]
        indexes = [
            models.Index(fields=["reason", "raised_at"], name="deficiency_reason_raised"),
            models.Index(
                fields=["case", "part"], condition=Q(holding=True), name="deficiency_holds"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(holding=True) | Q(specimen_failure=False),
                name="failed_specimen_held",
            ),
            models.CheckConstraint(condition=Q(note__regex=r"\S"), name="deficiency_note"),
        ]


class OralRequest(models.Model):
    """A request and the separate file owner for its written authorization."""

    case = models.OneToOneField("cases.Case", on_delete=models.PROTECT, related_name="oral_request")
    requested_at = models.DateTimeField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    reason = models.TextField(max_length=NOTE_LIMIT, blank=True, help_text=NARRATIVE_HELP)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(requested_at__lte=F("recorded_at")), name="oral_request_chronology"
            )
        ]


class Method(models.TextChoices):
    PHONE = "phone", "Phone"
    IN_PERSON = "in_person", "In person"
    EMAIL = "email", "Email"
    FAX = "fax", "Fax"
    ELECTRONIC = "electronic", "Electronic message"
    OTHER = "other", "Other"


class Result(models.TextChoices):
    ATTEMPTED = "attempted", "Could not reach the client"
    REACHED = "reached", "Reached the client"
    CONFIRMED = "confirmed", "Client confirmed relabelling"


class Contact(models.Model):
    """One attempt, conversation or solicitation. Names stay out of audit snapshots."""

    deficiency = models.ForeignKey(
        Deficiency, on_delete=models.PROTECT, related_name="contacts", null=True, blank=True
    )
    oral_request = models.ForeignKey(
        OralRequest, on_delete=models.PROTECT, related_name="contacts", null=True, blank=True
    )
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    staff_name = models.CharField(max_length=320, editable=False)
    client_contact = models.ForeignKey(
        "clients.ClientContact", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    client_name = models.CharField(max_length=160, editable=False, blank=True)
    contact_revision = models.PositiveIntegerField(null=True, blank=True)
    # A confirmation applies to the case and parts as they stood at contact.
    case_revision = models.PositiveIntegerField()
    parts_revision = models.PositiveBigIntegerField()
    # Only confirmations need the receipt history. A first transcription counts as zero.
    receipt_corrections = models.PositiveBigIntegerField(default=0, db_default=0, editable=False)
    method = models.CharField(max_length=16, choices=Method)
    result = models.CharField(max_length=16, choices=Result)
    occurred_at = models.DateTimeField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["occurred_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(deficiency__isnull=False, oral_request__isnull=True)
                | Q(deficiency__isnull=True, oral_request__isnull=False)
                & ~Q(result=Result.CONFIRMED),
                name="contact_one_subject",
            ),
            models.CheckConstraint(
                condition=Q(
                    result=Result.ATTEMPTED,
                    client_contact__isnull=True,
                    contact_revision__isnull=True,
                    client_name="",
                )
                | Q(
                    result__in=[Result.REACHED, Result.CONFIRMED],
                    client_contact__isnull=False,
                    contact_revision__isnull=False,
                    client_name__regex=r"\S",
                ),
                name="contact_names_participant",
            ),
            models.CheckConstraint(
                condition=Q(occurred_at__lte=F("recorded_at")), name="contact_chronology"
            ),
            models.CheckConstraint(condition=Q(method__in=Method.values), name="contact_method"),
        ]


class Outcome(models.TextChoices):
    ACCEPT = "accept", "Accepted"
    RELABEL = "relabel", "Relabelled"
    REJECT = "reject", "Rejected"


class Decision(models.Model):
    """A disposition applies to the affected letters, frozen in case order."""

    deficiency = models.OneToOneField(Deficiency, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=16, choices=Outcome)
    note = models.TextField(max_length=NOTE_LIMIT, help_text=NARRATIVE_HELP)
    confirmation = models.OneToOneField(
        Contact, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reviewed_material = models.BooleanField(default=False)
    parts = ArrayField(models.CharField(max_length=2), default=list)
    condition = models.TextField(max_length=REPORT_LIMIT, blank=True, help_text=NARRATIVE_HELP)
    disposition = models.TextField(max_length=REPORT_LIMIT, blank=True, help_text=NARRATIVE_HELP)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["decided_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome=Outcome.RELABEL, confirmation__isnull=False)
                | Q(outcome__in=[Outcome.ACCEPT, Outcome.REJECT], confirmation__isnull=True),
                name="relabel_has_confirmation",
            ),
            models.CheckConstraint(condition=Q(note__regex=r"\S"), name="decision_note"),
            models.CheckConstraint(condition=Q(parts__len__gt=0), name="decision_has_parts"),
        ]


class RejectedPart(models.Model):
    """Permanent exclusion from new work. Keep every earlier record in place."""

    part = models.OneToOneField("cases.Part", on_delete=models.PROTECT, related_name="rejection")
    decision = models.ForeignKey(Decision, on_delete=models.PROTECT, related_name="rejections")
