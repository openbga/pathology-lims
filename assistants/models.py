"""Assistant access (docs/assistant-access.md): the laboratory's policy, the assistants it allows,
each person's approved connection, its credentials (digests only) and the content-free history.

An approved connection reads whom it acts for and the laboratory's set-up (assistants.registry)
and, where the laboratory and the person allowed them, case work, one case's clinical text and the
identity of one case's patient; a connection never gains a tool it was not approved for.
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.request_logging import current_request_id


def _codes():
    return ArrayField(models.CharField(max_length=80), default=list, blank=True)


class Disclosure(models.TextChoices):
    """The class of every field a look-up can return (assistants.schema.Field). A field with no
    class is never returned. Case work is patient information, behind a setting for one assistant
    at a time that starts off (Client.case_work). Clinical text, the narrative of one case, is a
    further setting on top of case work (Client.clinical_text). Patient identity, a patient's
    identifying details one at a time, is another (Client.patient_identity), returned only to a
    holder of "Can view patient information"."""

    ACCOUNT = "account", "Your account"
    SETUP = "setup", "Laboratory set-up"
    CASE_WORK = "case_work", "Case work (patient information)"
    CLINICAL_TEXT = "clinical_text", "Clinical text (patient information)"
    PATIENT_IDENTITY = "patient_identity", "Patient identity (patient information)"


class Policy(models.Model):
    """The absent row has the same effect as a policy that has never been switched on."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    is_enabled = models.BooleanField(default=False)
    roles = _codes()
    metadata_hosts = ArrayField(models.CharField(max_length=253), default=list, blank=True)
    lifetime_days = models.PositiveSmallIntegerField(default=30)
    idle_days = models.PositiveSmallIntegerField(default=7)
    calls_per_minute = models.PositiveIntegerField(default=60)
    revision = models.PositiveIntegerField(default=0)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(pk=1), name="assistant_single_policy"),
            models.CheckConstraint(
                condition=Q(
                    lifetime_days__range=(1, 90), idle_days__range=(1, 30), calls_per_minute__gt=0
                ),
                name="assistant_positive_limits",
            ),
        ]

    def __str__(self):
        return "Assistant access"


class Client(models.Model):
    """One assistant registered by hand, with its exact return addresses.

    Case work (patient information) reaches only a registered assistant, never one named by a
    metadata document, and only while `case_work` is on: an administrator switches it on after
    recording, with a reason, that the laboratory has a written agreement covering patient
    information sent to the service behind it (`agreement`, who recorded it and when). The
    application records the statement and judges nothing. Clinical text, the narrative of one case
    at a time, reaches it only while `clinical_text` is on too, which needs case work; a patient's
    identifying details only while `patient_identity` is on, which needs case work too."""

    client_id = models.CharField(max_length=512, unique=True)
    name = models.CharField(max_length=120)
    redirect_uris = ArrayField(models.CharField(max_length=2048), default=list)
    is_active = models.BooleanField(default=True)
    agreement = models.TextField(max_length=2000, blank=True, default="", db_default="")
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    agreed_at = models.DateTimeField(null=True, blank=True)
    case_work = models.BooleanField(default=False, db_default=False)
    clinical_text = models.BooleanField(default=False, db_default=False)
    patient_identity = models.BooleanField(default=False, db_default=False)
    revision = models.PositiveIntegerField(default=1)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ("name", "pk")
        constraints = [
            models.CheckConstraint(
                condition=Q(agreement="", agreed_by__isnull=True, agreed_at__isnull=True)
                | (~Q(agreement="") & Q(agreed_by__isnull=False, agreed_at__isnull=False)),
                name="assistant_agreement_recorded",
            ),
            models.CheckConstraint(
                condition=Q(case_work=False) | (Q(is_active=True) & ~Q(agreement="")),
                name="assistant_case_work_agreement",
            ),
            models.CheckConstraint(
                condition=Q(clinical_text=False) | Q(case_work=True),
                name="assistant_clinical_text_case_work",
            ),
            models.CheckConstraint(
                condition=Q(patient_identity=False) | Q(case_work=True),
                name="assistant_patient_identity_case_work",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def allows_case_work(self):
        return self.is_active and self.case_work and bool(self.agreement)

    @property
    def allows_clinical_text(self):
        return self.allows_case_work and self.clinical_text

    @property
    def allows_patient_identity(self):
        return self.allows_case_work and self.patient_identity


class Connection(models.Model):
    """The signed-in person's approval. Its terms never change and its tools never grow."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    client_id = models.CharField(max_length=512)
    client_name = models.CharField(max_length=120)
    registration = models.ForeignKey(Client, on_delete=models.PROTECT, null=True, related_name="+")
    redirect_uri = models.CharField(max_length=2048)
    resource = models.CharField(max_length=512)
    # A digest of the account's stored password hash at approval: a new password ends the
    # connection, as it ends the account's other sessions (assistants.base.revoked).
    password_digest = models.CharField(max_length=64, blank=True)
    # The newest deactivation and compromised-password records of the account at approval, by id:
    # a later one ends the connection (assistants.base.revoked).
    deactivation_seen = models.BigIntegerField(default=0)
    compromised_seen = models.BigIntegerField(default=0)
    tools = _codes()
    # Whether the person approved case work for this connection, on a page that said it is
    # patient information. Only for a registered assistant with case work on at the approval.
    case_work = models.BooleanField(default=False, db_default=False)
    # Whether the person also approved one case's clinical text, on a page that said so. Only with
    # case work, for a registered assistant with clinical text on at the approval.
    clinical_text = models.BooleanField(default=False, db_default=False)
    # Whether the person also approved patient identity, on a page that said so, after confirming
    # it is them, while they held "Can view patient information". Only with case work, for a
    # registered assistant with patient identity on at the approval.
    patient_identity = models.BooleanField(default=False, db_default=False)
    approved_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True)
    window_start = models.DateTimeField(null=True)
    calls = models.PositiveIntegerField(default=0)
    ended_at = models.DateTimeField(null=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    end_reason = models.TextField(blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("-approved_at", "-pk")
        indexes = [
            models.Index(fields=["user", "-approved_at"], name="assistant_owner_connections"),
            models.Index(
                fields=["client_id"], condition=Q(ended_at=None), name="assistant_live_clients"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(expires_at__gt=models.F("approved_at")),
                name="assistant_connection_expires",
            ),
            models.CheckConstraint(
                condition=Q(case_work=False) | Q(registration__isnull=False),
                name="assistant_case_work_registered",
            ),
            models.CheckConstraint(
                condition=Q(clinical_text=False) | Q(case_work=True),
                name="assistant_connection_clinical_text",
            ),
            models.CheckConstraint(
                condition=Q(patient_identity=False) | Q(case_work=True),
                name="assistant_connection_patient_identity",
            ),
        ]

    def __str__(self):
        return f"{self.client_name} for account {self.user_id}"


class Credential(models.Model):
    class Kind(models.TextChoices):
        CODE = "code", "Authorization code"
        ACCESS = "access", "Access token"
        REFRESH = "refresh", "Refresh token"

    connection = models.ForeignKey(Connection, on_delete=models.PROTECT, related_name="credentials")
    digest = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=10, choices=Kind)
    challenge = models.CharField(max_length=43, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="code") & ~Q(challenge="")
                | Q(kind__in=["access", "refresh"], challenge=""),
                name="assistant_code_has_challenge",
            ),
        ]

    def __str__(self):
        return self.get_kind_display()


class Activity(models.Model):
    """One decision, exchange, renewal, ending or call. Never a request's or an answer's content."""

    class Action(models.TextChoices):
        APPROVAL = "approval", "Connection approved"
        REFUSAL = "refusal", "Connection refused"
        TOKEN = "token", "Authorization exchanged"
        REFRESH = "refresh", "Connection renewed"
        ENDED = "ended", "Connection ended"
        CALL = "call", "Assistant request"

    class Outcome(models.TextChoices):
        ALLOWED = "allowed", "Allowed"
        DENIED = "denied", "Refused"
        INVALID = "invalid", "Invalid request"
        LIMITED = "limited", "Rate limited"

    occurred_at = models.DateTimeField(default=timezone.now)
    request_ref = models.CharField(max_length=32, blank=True, default=current_request_id)
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    connection = models.ForeignKey(
        Connection, null=True, on_delete=models.PROTECT, related_name="+"
    )
    client_name = models.CharField(max_length=120, blank=True)
    action = models.CharField(max_length=12, choices=Action)
    outcome = models.CharField(max_length=12, choices=Outcome)
    operation = models.CharField(max_length=80, blank=True)
    # A look-up's rows returned (a list) and the classes of the fields it sent. Never the input or
    # the answer.
    row_count = models.PositiveSmallIntegerField(null=True)
    classes = ArrayField(models.CharField(max_length=80), default=list, db_default=[], blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("-occurred_at", "-pk")
        indexes = [
            models.Index(fields=["-occurred_at", "-id"], name="assistant_activity_latest"),
            models.Index(fields=["account", "-occurred_at"], name="assistant_activity_person"),
        ]

    def __str__(self):
        return self.get_action_display()
