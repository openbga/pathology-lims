"""An append-only case log of significant findings and successful conversations.

A raise starts one episode, described in words or about one recorded clinical
result. Only its retraction can replace it. A conversation
starts a separate chain, either ordinary or explicitly linked to one episode.
A correction replaces one conversation in place in that chain, a void ends
the chain. Each revision retains its original recording time and sequence.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

FINDING_LIMIT = 500
MESSAGE_LIMIT = 4000
REASON_LIMIT = 2000


class CallKind(models.TextChoices):
    RAISED = "raised", "Significant finding"
    RETRACTED = "retracted", "Finding retracted"
    RECORDED = "recorded", "Communication recorded"
    CORRECTED = "corrected", "Communication corrected"
    VOIDED = "voided", "Communication voided"


class CallMethod(models.TextChoices):
    PHONE = "phone", "Phone"
    IN_PERSON = "in_person", "In person"


COMMUNICATIONS = (CallKind.RECORDED, CallKind.CORRECTED)


class CallEntry(models.Model):
    """One attributed event in lock order, including the route at the time.

    Migrations 0012 and 0030 check the event against the current case, recipient, prior
    entries, assignment, issue and flagged result. Never display a participant from a live join.
    """

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="call_entries")
    sequence = models.PositiveIntegerField()
    kind = models.CharField(max_length=12, choices=CallKind)
    recorded_at = models.DateTimeField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_by_name = models.CharField(max_length=320)
    assignment = models.ForeignKey(
        "signout.Assignment", on_delete=models.PROTECT, null=True, related_name="+"
    )
    latest_issue = models.ForeignKey(
        "reports.ReportVersion", on_delete=models.PROTECT, null=True, related_name="+"
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="+")
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, null=True, related_name="+"
    )
    # Latest move or ordering-site correction, even on return to an earlier route.
    boundary = models.ForeignKey(
        "cases.CaseCorrection", on_delete=models.PROTECT, null=True, related_name="+"
    )
    supersedes = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, related_name="replacement"
    )
    first_sequence = models.PositiveIntegerField()
    first_recorded_at = models.DateTimeField()
    first_received_at = models.DateTimeField()
    reason = models.TextField(max_length=REASON_LIMIT, blank=True)

    description = models.TextField(max_length=FINDING_LIMIT, blank=True)
    # The result a flag is about. Its description then names the test and the specimen, never
    # what the result says. Null on a finding in words and on every other entry.
    clinical_result = models.ForeignKey(
        "clinical.ClinicalResult", on_delete=models.PROTECT, null=True, related_name="+"
    )
    finding = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, related_name="communications"
    )
    speaker = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    speaker_name = models.CharField(max_length=320, blank=True)
    # History retains a login fallback. Only a name supplied at recording may print.
    speaker_has_name = models.BooleanField(default=False)
    affiliation = models.ForeignKey(
        "clients.ClinicianAffiliation", on_delete=models.PROTECT, null=True, related_name="+"
    )
    clinician = models.ForeignKey(
        "clients.Clinician", on_delete=models.PROTECT, null=True, related_name="+"
    )
    affiliation_revision = models.PositiveIntegerField(null=True)
    contact = models.ForeignKey(
        "clients.ClientContact", on_delete=models.PROTECT, null=True, related_name="+"
    )
    recipient_name = models.CharField(max_length=320, blank=True)
    recipient_revision = models.PositiveIntegerField(null=True)
    # Null means the participant served the organization as a whole.
    recipient_site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, null=True, related_name="+"
    )
    method = models.CharField(max_length=12, choices=CallMethod, blank=True)
    occurred_at = models.DateTimeField(null=True)
    message = models.TextField(max_length=MESSAGE_LIMIT, blank=True)
    read_back = models.BooleanField(null=True)

    class Meta:
        default_permissions = ()
        ordering = ["case_id", "sequence"]
        indexes = [
            models.Index(
                fields=["recorded_at", "case"],
                condition=Q(kind=CallKind.RAISED),
                name="call_raised_by_time",
            ),
            models.Index(
                fields=["finding", "first_recorded_at", "first_sequence"],
                condition=Q(kind__in=COMMUNICATIONS),
                name="call_first_by_finding",
            ),
        ]
        constraints = [
            models.UniqueConstraint(fields=["case", "sequence"], name="call_sequence_once"),
            models.CheckConstraint(
                condition=Q(recorded_by_name__regex=r"\S"), name="call_recorder_name"
            ),
            models.CheckConstraint(
                condition=Q(
                    kind__in=[CallKind.RAISED, CallKind.RECORDED],
                    supersedes__isnull=True,
                    reason="",
                )
                | Q(
                    kind__in=[CallKind.RETRACTED, CallKind.CORRECTED, CallKind.VOIDED],
                    supersedes__isnull=False,
                    reason__regex=r"\S",
                ),
                name="call_reason_on_revision",
            ),
            models.CheckConstraint(
                condition=Q(kind=CallKind.RAISED, description__regex=r"\S", finding__isnull=True)
                | Q(kind=CallKind.RETRACTED, description="", finding__isnull=True)
                | Q(kind__in=[*COMMUNICATIONS, CallKind.VOIDED], description=""),
                name="call_description_on_finding",
            ),
            models.CheckConstraint(
                condition=Q(clinical_result__isnull=True) | Q(kind=CallKind.RAISED),
                name="call_result_on_finding",
            ),
            models.CheckConstraint(
                condition=Q(
                    kind__in=COMMUNICATIONS,
                    speaker__isnull=False,
                    speaker_name__regex=r"\S",
                    recipient_name__regex=r"\S",
                    recipient_revision__isnull=False,
                    method__in=CallMethod.values,
                    occurred_at__isnull=False,
                    occurred_at__gte=models.F("first_received_at"),
                    occurred_at__lte=models.F("first_recorded_at"),
                    message__regex=r"\S",
                    read_back__isnull=False,
                )
                | Q(
                    kind__in=[CallKind.RAISED, CallKind.RETRACTED, CallKind.VOIDED],
                    speaker__isnull=True,
                    speaker_name="",
                    speaker_has_name=False,
                    recipient_name="",
                    recipient_revision__isnull=True,
                    recipient_site__isnull=True,
                    method="",
                    occurred_at__isnull=True,
                    message="",
                    read_back__isnull=True,
                ),
                name="call_conversation_facts",
            ),
            models.CheckConstraint(
                condition=Q(
                    kind__in=COMMUNICATIONS,
                    affiliation__isnull=False,
                    affiliation_revision__isnull=False,
                    clinician__isnull=False,
                    contact__isnull=True,
                )
                | Q(
                    kind__in=COMMUNICATIONS,
                    affiliation__isnull=True,
                    affiliation_revision__isnull=True,
                    clinician__isnull=True,
                    contact__isnull=False,
                )
                | Q(
                    kind__in=[CallKind.RAISED, CallKind.RETRACTED, CallKind.VOIDED],
                    affiliation__isnull=True,
                    affiliation_revision__isnull=True,
                    clinician__isnull=True,
                    contact__isnull=True,
                ),
                name="call_one_recipient",
            ),
        ]
