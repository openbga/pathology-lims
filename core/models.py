import uuid

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MaxValueValidator, MinValueValidator, URLValidator
from django.db import models
from django.db.models.functions import Now

from .request_logging import current_request_id

MAX_LOGO_BYTES = 512 * 1024
FIXATIVE_LIMIT_MAX_HOURS = 720  # 30 days
ORAL_LIMIT_MAX_DAYS = 32767  # PostgreSQL smallint
CASE_DELAY_MAX_DAYS = 32767  # PostgreSQL smallint
INTRAOPERATIVE_REPORT_MAX_MINUTES = 32767  # PostgreSQL smallint
PORTAL_ORDER_LIMIT_MAX_DAYS = 32767  # PostgreSQL smallint
UNOPENED_REPORT_LIMIT_MAX_DAYS = 32767  # PostgreSQL smallint
SEND_OUT_REPORT_LIMIT_MAX_DAYS = 32767  # PostgreSQL smallint


class LabLogoManager(models.Manager):
    """Default queries never load the image bytes; use `with_image()` to serve or render one."""

    def get_queryset(self):
        return super().get_queryset().defer("image")

    def with_image(self):
        return super().get_queryset()


class LabLogo(models.Model):
    """An image the laboratory uploaded as its logo, kept once per distinct file.

    Rows are never changed or deleted (database trigger), so the profile history can name each
    logo by content hash and still show it. core.lab_profile validates and stores uploads.
    """

    sha256 = models.CharField(max_length=64, unique=True)
    image = models.BinaryField()
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    filename = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    objects = LabLogoManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(size__gt=0, size__lte=MAX_LOGO_BYTES), name="lab_logo_size"
            )
        ]


class CallLogPlacement(models.TextChoices):
    OFF = "off", "Do not print"
    AFTER_DIAGNOSES = "after_diagnoses", "After diagnoses"
    BEFORE_SIGNATURE = "before_signature", "Before signature"


class Lab(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    name = models.CharField(max_length=160)
    timezone = models.CharField(max_length=64, default="America/New_York")
    record_retention_statement = models.TextField(
        blank=True,
        max_length=8000,
        help_text="Laboratory-entered electronic record-retention policy; no automatic deletion.",
    )
    record_retention_revision = models.PositiveIntegerField(default=1)
    # The laboratory's identity as staff and clients see it (core.lab_profile).
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    website = models.CharField(
        max_length=200,
        blank=True,
        validators=[URLValidator(schemes=["http", "https"])],
    )
    logo = models.ForeignKey(
        LabLogo, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A threshold the laboratory decides (core.lab_profile.save_fixative_limit); the software ships
    # no default. Empty means not set.
    fixative_limit_hours = models.PositiveSmallIntegerField(
        "Longest time in fixative before grossing",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(FIXATIVE_LIMIT_MAX_HOURS)],
        help_text=(
            f"Hours, from 1 to {FIXATIVE_LIMIT_MAX_HOURS}, from when the tissue was placed in "
            "fixative (recorded on the part) to grossing. Leave it empty when your laboratory has "
            "not set one: the dashboard figure and the grossing queue filter stay hidden until it "
            "is set."
        ),
    )

    oral_authorization_limit_days = models.PositiveSmallIntegerField(
        "Oral authorization limit",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(ORAL_LIMIT_MAX_DAYS)],
        help_text=(
            f"Enter 1 to {ORAL_LIMIT_MAX_DAYS} calendar days from receipt. Leave this blank "
            "to track pending requests without flagging any as past the limit."
        ),
    )

    case_delay_days = models.PositiveSmallIntegerField(
        "Days before a case counts as delayed",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(CASE_DELAY_MAX_DAYS)],
        help_text=(
            f"Enter 1 to {CASE_DELAY_MAX_DAYS} calendar days from receipt. A case counts as "
            "delayed only after this many days. Leave this blank to hide delay figures."
        ),
    )

    intraoperative_report_minutes = models.PositiveSmallIntegerField(
        "Minutes for an intraoperative report",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(INTRAOPERATIVE_REPORT_MAX_MINUTES)],
        help_text=(
            f"Enter 1 to {INTRAOPERATIVE_REPORT_MAX_MINUTES} whole minutes from consultation "
            "receipt to reporting. Leave this blank to hide the timing figure."
        ),
    )

    portal_order_limit_days = models.PositiveSmallIntegerField(
        "Days before a portal order counts as late",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(PORTAL_ORDER_LIMIT_MAX_DAYS)],
        help_text=(
            f"Enter 1 to {PORTAL_ORDER_LIMIT_MAX_DAYS} calendar days from collection. An order "
            "without a case counts as late only after this many days. Leave this blank to mark no "
            "order as late."
        ),
    )

    unopened_report_limit_days = models.PositiveSmallIntegerField(
        "Days before an unopened report counts as late",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(UNOPENED_REPORT_LIMIT_MAX_DAYS)],
        help_text=(
            f"Enter 1 to {UNOPENED_REPORT_LIMIT_MAX_DAYS} calendar days from signing. A report the "
            "ordering practice has not opened counts as late only after this many days. Leave this "
            "blank to mark no report as late."
        ),
    )

    send_out_report_limit_days = models.PositiveSmallIntegerField(
        "Days before a send-out report counts as late",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(SEND_OUT_REPORT_LIMIT_MAX_DAYS)],
        help_text=(
            f"Enter 1 to {SEND_OUT_REPORT_LIMIT_MAX_DAYS} calendar days from the date sent. A "
            "send-out that waits for a report counts as late only after this many days. Leave this "
            "blank to mark no send-out as late."
        ),
    )

    call_log_placement = models.CharField(
        "Call log on reports",
        max_length=16,
        choices=CallLogPlacement.choices,
        default=CallLogPlacement.OFF,
        db_default=CallLogPlacement.OFF,
    )
    # Signing reviews bind this as well as placement, so changing the choice back still
    # requires new review.
    call_log_revision = models.PositiveBigIntegerField(default=1, db_default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="single_lab"),
            models.CheckConstraint(
                condition=models.Q(
                    call_log_placement__in=CallLogPlacement.values, call_log_revision__gte=1
                ),
                name="lab_call_log_placement_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(portal_order_limit_days__isnull=True)
                | models.Q(
                    portal_order_limit_days__gte=1,
                    portal_order_limit_days__lte=PORTAL_ORDER_LIMIT_MAX_DAYS,
                ),
                name="lab_portal_order_limit_range",
                violation_error_message=(
                    f"Choose from 1 to {PORTAL_ORDER_LIMIT_MAX_DAYS} days, or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(unopened_report_limit_days__isnull=True)
                | models.Q(
                    unopened_report_limit_days__gte=1,
                    unopened_report_limit_days__lte=UNOPENED_REPORT_LIMIT_MAX_DAYS,
                ),
                name="lab_unopened_report_limit_range",
                violation_error_message=(
                    f"Choose from 1 to {UNOPENED_REPORT_LIMIT_MAX_DAYS} days, or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(send_out_report_limit_days__isnull=True)
                | models.Q(
                    send_out_report_limit_days__gte=1,
                    send_out_report_limit_days__lte=SEND_OUT_REPORT_LIMIT_MAX_DAYS,
                ),
                name="lab_send_out_report_limit_range",
                violation_error_message=(
                    f"Choose from 1 to {SEND_OUT_REPORT_LIMIT_MAX_DAYS} days, or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(intraoperative_report_minutes__isnull=True)
                | models.Q(
                    intraoperative_report_minutes__gte=1,
                    intraoperative_report_minutes__lte=INTRAOPERATIVE_REPORT_MAX_MINUTES,
                ),
                name="lab_intraoperative_report_range",
                violation_error_message=(
                    f"Choose from 1 to {INTRAOPERATIVE_REPORT_MAX_MINUTES} whole minutes, "
                    "or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(case_delay_days__isnull=True)
                | models.Q(case_delay_days__gte=1, case_delay_days__lte=CASE_DELAY_MAX_DAYS),
                name="lab_case_delay_range",
                violation_error_message=(
                    f"Choose from 1 to {CASE_DELAY_MAX_DAYS} days, or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(oral_authorization_limit_days__isnull=True)
                | models.Q(
                    oral_authorization_limit_days__gte=1,
                    oral_authorization_limit_days__lte=ORAL_LIMIT_MAX_DAYS,
                ),
                name="lab_oral_authorization_limit_range",
                violation_error_message=(
                    f"Choose from 1 to {ORAL_LIMIT_MAX_DAYS} days, or leave it empty."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(fixative_limit_hours__isnull=True)
                | models.Q(
                    fixative_limit_hours__gte=1,
                    fixative_limit_hours__lte=FIXATIVE_LIMIT_MAX_HOURS,
                ),
                name="lab_fixative_limit_range",
                violation_error_message=(
                    f"Choose from 1 to {FIXATIVE_LIMIT_MAX_HOURS} hours, or leave it empty."
                ),
            ),
        ]

    @property
    def address_lines(self):
        """Address as display lines; empty when no part is recorded."""
        locality = " ".join(
            part
            for part in (
                f"{self.city}," if self.city and self.region else self.city,
                self.region,
                self.postal_code,
            )
            if part
        )
        return [
            line
            for line in (self.address_line1, self.address_line2, locality, self.country)
            if line
        ]


class LabCertificate(models.Model):
    """A certification or accreditation the laboratory holds, as the laboratory records it.

    Staff quote these identifiers to clients. The application checks nothing against a
    certificate and makes no certification or accreditation claim. core.lab_profile holds who
    may change one.
    """

    authority = models.CharField("Issuing authority", max_length=160)
    program = models.CharField("Program or scope", max_length=160, blank=True)
    number = models.CharField("Certificate or laboratory ID", max_length=80)
    valid_from = models.DateField(null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    position = models.PositiveSmallIntegerField("List position", default=0)

    class Meta:
        ordering = ["position", "authority", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(valid_from__isnull=True)
                | models.Q(valid_until__isnull=True)
                | models.Q(valid_until__gte=models.F("valid_from")),
                name="lab_certificate_valid_range",
                violation_error_message="Valid until cannot be earlier than Valid from.",
            )
        ]

    def __str__(self):
        return f"{self.authority} {self.number}"


class LabContact(models.Model):
    """A person or office the laboratory names for one responsibility, as the laboratory records
    it: its security contact and its privacy contact (core.lab_profile).

    The application checks nothing against a contact and designates no one. A row is written the
    first time an administrator saves that contact, never by a migration, so an empty database
    stays empty (core.demo). `revision` is the stale-edit check of the contact's form.
    """

    class Kind(models.TextChoices):
        SECURITY = "security", "Security contact"
        PRIVACY = "privacy", "Privacy contact"
        # Named for the record (controlled documents show it); like the other contacts, nothing
        # is checked against it and it gives no account any right.
        DIRECTOR = "director", "Laboratory director"

    kind = models.CharField(max_length=20, choices=Kind.choices, unique=True)
    name = models.CharField("Name or office", max_length=160, blank=True)
    title = models.CharField("Title or role", max_length=160, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(name__gt="") | models.Q(title="", email="", phone=""),
                name="lab_contact_named",
                violation_error_message="Give the name of the person or office.",
            )
        ]

    def __str__(self):
        return self.get_kind_display()

    @property
    def is_recorded(self):
        return bool(self.name)


class SessionLimit(models.Model):
    """How long a session of one kind of account may last, as the laboratory sets it within fixed
    bounds (core.session_limits; accounts.sessions applies it). An audience without a row has the
    starting values: rows are written the first time an administrator saves that audience's
    limits, never by a migration, so an empty database stays empty (core.demo). `revision` is the
    stale-edit check of the form."""

    class Audience(models.TextChoices):
        STAFF = "staff", "Staff"
        PORTAL = "portal", "Client portal"

    audience = models.CharField(max_length=20, choices=Audience.choices, unique=True)
    inactivity_minutes = models.PositiveSmallIntegerField("Sign out after no activity for")
    maximum_hours = models.PositiveSmallIntegerField("Longest session")
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(inactivity_minutes__gte=5, inactivity_minutes__lte=60),
                name="session_limit_inactivity_bounds",
                violation_error_message="Choose from 5 to 60 minutes.",
            ),
            models.CheckConstraint(
                condition=models.Q(maximum_hours__gte=1, maximum_hours__lte=24),
                name="session_limit_maximum_bounds",
                violation_error_message="Choose from 1 to 24 hours.",
            ),
        ]

    def __str__(self):
        return self.get_audience_display()


class SecondFactorRule(models.Model):
    """Which accounts the laboratory requires to have a second sign-in factor (core.second_factor;
    accounts.enrolment applies it at sign-in). One row, written the first time an administrator
    saves the rule, never by a migration, so an empty database stays empty (core.demo); until then
    nothing is required. `revision` is the stale-edit check of the form."""

    # Every account that is not a client portal account.
    staff = models.BooleanField("Every staff account", default=False)
    # Staff accounts holding any of these roles (accounts.roles.ROLES), as the application counts
    # them: the admin role does the work of the others, so it is covered by any of them.
    roles = ArrayField(
        models.CharField(max_length=40),
        verbose_name="Staff with these roles",
        default=list,
        blank=True,
    )
    patient_information = models.BooleanField(
        "Staff who can view patient information", default=False
    )
    admin_console = models.BooleanField("Accounts that can open the admin console", default=False)
    portal = models.BooleanField("Client portal accounts", default=False)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="second_factor_rule_single"),
        ]

    def __str__(self):
        return "Second sign-in factor"


class RevealConfirmationRule(models.Model):
    """Whether staff confirm it is them before the first reveal of patient information in a
    session (core.reveal_confirmation applies it to every reveal). One row, written the first time
    an administrator saves the rule, never by a migration, so an empty database stays empty
    (core.demo); until then nothing is asked. `revision` is the stale-edit check of the form."""

    first_reveal = models.BooleanField(
        "Confirm it is you before the first reveal in a session", default=False
    )
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1), name="reveal_confirmation_rule_single"
            ),
        ]

    def __str__(self):
        return "Confirmation before revealing patient information"


class AuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Date the INSERT on the database clock after the change's locks. Send Now() even on
    # earlier schemas. The column default covers omitted values and enables INSERT RETURNING.
    occurred_at = models.DateTimeField(default=Now, db_default=Now(), editable=False, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    # The server-generated ID of the request the change was made in (core.request_logging), as its
    # access-log line and X-Request-ID header carry it; blank outside a request (scheduled jobs,
    # commands) and for events recorded before this column existed. The database default lets a
    # release still running while the migration applies go on inserting events.
    request_ref = models.CharField(
        "request ID", max_length=32, blank=True, default=current_request_id, db_default=""
    )

    class Meta:
        ordering = ["occurred_at", "id"]
        indexes = [
            models.Index(fields=["object_type", "object_id", "occurred_at"]),
            # Every change, newest first.
            models.Index(fields=["-occurred_at"], name="audit_event_recent"),
        ]


class AccessKind(models.TextChoices):
    """What an access record says was read (AccessRecord.kind)."""

    RECORD = "record", "Opened the record"
    HISTORY = "history", "Opened the change history"
    ACCESS = "access", "Opened who opened it"
    FILE = "file", "Downloaded a file"
    # Patient information (docs/safeguards.md): a patient's identifying details shown to staff, one
    # reveal at a time or as the matches of a search by name, and a patient found by the exact
    # value of an identifier.
    REVEALED = "revealed", "Revealed patient information"
    FOUND = "found", "Found by an identifier"


class AccessCapacity(models.TextChoices):
    """In which capacity an account read (AccessRecord.capacity): decided from the account as it
    was read for the page."""

    LABORATORY = "laboratory", "Laboratory staff"
    CLIENT = "client", "Client portal"


class AccessRecord(models.Model):
    """One sensitive read (core.access): a staff or portal account opened a record whose reads the
    laboratory must be able to trace, its change history or who opened it, or downloaded a file.
    Who, when, in which capacity, which record and the request ID; never what was shown.

    History, kept apart from the change history (AuditEvent) so that a record's changes stay
    readable: the database refuses to change or delete a row (core migration 0002); reset_demo
    empties the table with TRUNCATE, which row triggers do not see."""

    Kind = AccessKind
    Capacity = AccessCapacity

    id = models.BigAutoField(primary_key=True)
    # By the database's clock, when the record is written, just after the page was drawn; for a
    # read an emergency access use gave, the clock its decision read after the use's lock
    # (core.access.record_now).
    occurred_at = models.DateTimeField(db_default=Now())
    # The account, by id. Not a constraint in the database, as for the sign-in history: a record
    # outlives its account, and nothing about writing one waits for the account's row. Read
    # records by account_id; a join leaves out those of an account deleted by other means.
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # access_record_account leads with it
        related_name="+",
    )
    capacity = models.CharField(max_length=12, choices=Capacity.choices)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    # The record read, as its model label and primary key (core depends on no other application):
    # for a file, the attachment.
    object_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    request_ref = models.CharField("request ID", max_length=32, blank=True)
    # The emergency access use (emergency.models.EmergencyUse) that let the account read this,
    # by id, when one did: the read is marked as emergency access. Staff only (the constraint).
    emergency_use_id = models.BigIntegerField(null=True, blank=True)
    # The assistant connection (assistants.models.Connection) the read was made through, by id,
    # when an assistant made it as the account (core.access.record_assistant_read): the read is
    # marked with that assistant. Staff only, never with an emergency access use (the constraint).
    assistant_connection_id = models.BigIntegerField(null=True, blank=True)
    # Where a record may move, remember its patient in the reading that showed it. No foreign
    # key, like the target above. Older reads may have no recorded link.
    patient_at_read_id = models.BigIntegerField(null=True, blank=True)
    # The organization a portal account belonged to in the reading that showed the record. An
    # account can move to another organization later. No foreign key, like the target above. Older
    # portal reads have none, and a staff read never has one (the constraint).
    client_at_read_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        # Written only by core.access: no model permission to grant, and no admin.
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["object_type", "object_id", "-occurred_at"], name="access_record_object"
            ),
            models.Index(fields=["account", "-occurred_at"], name="access_record_account"),
            models.Index(fields=["-occurred_at"], name="access_record_recent"),
            models.Index(
                fields=["patient_at_read_id", "-occurred_at"],
                condition=models.Q(patient_at_read_id__isnull=False),
                name="access_record_patient",
            ),
            models.Index(
                fields=["emergency_use_id", "occurred_at"],
                condition=models.Q(emergency_use_id__isnull=False),
                name="access_record_emergency",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=AccessKind.values), name="access_record_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(capacity__in=AccessCapacity.values),
                name="access_record_capacity",
            ),
            models.CheckConstraint(
                condition=~models.Q(object_type="") & ~models.Q(object_id=""),
                name="access_record_object_named",
            ),
            models.CheckConstraint(
                condition=models.Q(emergency_use_id__isnull=True)
                | models.Q(capacity=AccessCapacity.LABORATORY),
                name="access_record_emergency_staff",
            ),
            models.CheckConstraint(
                condition=models.Q(assistant_connection_id__isnull=True)
                | models.Q(capacity=AccessCapacity.LABORATORY, emergency_use_id__isnull=True),
                name="access_record_assistant_staff",
            ),
            models.CheckConstraint(
                condition=models.Q(client_at_read_id__isnull=True)
                | models.Q(capacity=AccessCapacity.CLIENT),
                name="access_record_client_portal",
            ),
        ]

    def __str__(self):
        return f"account {self.account_id} {self.kind} {self.object_type} {self.object_id}"


class Announcement(models.Model):
    """A notice the laboratory posts on the sign-in page, for its staff or for client users.

    core.announcements holds who may post one, who sees it and when it counts as showing.
    """

    class Tone(models.TextChoices):
        INFO = "info", "Notice"
        WARNING = "warning", "Important"

    title = models.CharField(max_length=120)
    body = models.TextField(max_length=2000)
    tone = models.CharField(max_length=10, choices=Tone.choices, default=Tone.INFO)
    show_on_sign_in = models.BooleanField(default=False)
    show_to_staff = models.BooleanField(default=False)
    show_to_clients = models.BooleanField(default=False)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-starts_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(show_on_sign_in=True)
                | models.Q(show_to_staff=True)
                | models.Q(show_to_clients=True),
                name="announcement_has_audience",
                violation_error_message="Choose at least one place to show this announcement.",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F("starts_at")),
                name="announcement_ends_after_start",
                violation_error_message="Show until must be later than Show from.",
            ),
        ]

    def __str__(self):
        return self.title


class UserPreference(models.Model):
    """One presentation setting of one user (core.preferences): a grid's columns, its page size
    and sort, the sidebar's state. Kept on the server, because lab workstations are shared."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="preferences"
    )
    key = models.CharField(max_length=120)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="unique_user_preference")
        ]

    def __str__(self):
        return f"{self.user} {self.key}"


class SignOffMeaning(models.TextChoices):
    """What a sign-off means (core.signoffs). Approved: the signer approves what was signed for
    use. Reviewed: the signer reviewed it. Acknowledged: the signer read it. Signed out: the
    pathologist signed out a case. Addendum signed: the pathologist added findings to an
    issued report. Amendment signed: the pathologist corrected an issued report."""

    APPROVED = "approved", "Approved"
    REVIEWED = "reviewed", "Reviewed"
    ACKNOWLEDGED = "acknowledged", "Acknowledged"
    SIGNED_OUT = "signed_out", "Signed out"
    ADDENDUM_SIGNED = "addendum_signed", "Addendum signed"
    AMENDMENT_SIGNED = "amendment_signed", "Amendment signed"


class SignOff(models.Model):
    """One person's signature on one record (core.signoffs): who signed, by name, username and the
    roles they held as they stood when they signed, what the signature means, when, and exactly
    what was signed (`content`, the bytes of a JSON document, which names the record) with its
    SHA-256 checksum. The password was entered again at signing. Written once: the database
    refuses to change or delete a row (migration 0012). reset_demo empties the table with
    TRUNCATE, which row triggers do not see.

    The record signed is named by its kind (`record_type`, an app label and model name) and its
    id, with no foreign key: a sign-off outlives nothing it names, since nothing it names is
    deleted, and one table serves every module that asks for a signature."""

    Meaning = SignOffMeaning

    id = models.BigAutoField(primary_key=True)
    record_type = models.CharField(max_length=60)
    record_id = models.BigIntegerField()
    meaning = models.CharField(max_length=20, choices=SignOffMeaning.choices)
    # The signer, by id as for access records: a record outlives its account. Its name, username
    # and roles are kept as they stood when it signed: they are part of what was signed.
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    signer_name = models.TextField()
    signer_username = models.CharField(max_length=150)
    signer_roles = models.CharField(max_length=200)
    # The time of the signed change, or the application's clock when signing (core.signoffs).
    signed_at = models.DateTimeField()
    # Exactly what was signed: the record's facts and the sign-off itself, as JSON with sorted
    # keys and no spaces (core.signoffs.signed_content).
    content = models.TextField()
    checksum = models.CharField("SHA-256 checksum", max_length=64)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by core.signoffs: no model permission to grant, and no admin.
        default_permissions = ()
        verbose_name = "sign-off"
        indexes = [
            models.Index(fields=["record_type", "record_id", "signed_at"], name="sign_off_record")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(meaning__in=SignOffMeaning.values), name="sign_off_meaning"
            ),
            models.CheckConstraint(
                condition=models.Q(checksum__regex=r"^[0-9a-f]{64}$"), name="sign_off_checksum"
            ),
        ]

    def __str__(self):
        return f"{self.get_meaning_display()} by account {self.signed_by_id}"
