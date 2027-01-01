"""A case's report and its signed versions, each kept exactly as it was released.

A case has one report (Report), made when it is signed out, and the report has its versions
(ReportVersion), numbered after the case: S26-000123-R1 for the first. A version holds its frozen
content (`content`: the JSON document reports.content built from the case's records as they stood
under the sign-out's locks, with the signer and the signing time), the SHA-256 checksum of that
document, the sign-off that signed it (core.SignOff) and who signed it and when. Its PDF
(ReportFile) is rendered from that content alone and kept beside it with its own checksum
and size.

Release is the signing: a version is released when its sign-off commits, and nothing lies between.
The first version is the original. Each addendum names the version it supplements. Several
addenda can supplement the same version without changing any earlier findings. An amendment
replaces exactly one version, keeping the earlier issue intact. Its final revision belongs
to its signer. A colleague's draft for the same target remains as superseded history.

Nothing here is changed or deleted, and the database refuses it whatever path tries (migration
0002): a version keeps its content, checksum, sign-off and number for good, and so does its file.
The database also checks, as each is written, that a version's number follows its case's number,
that sequence 1 is the original and each version follows the one before, that the content and the
PDF match their checksums, and that the version's sign-off signed this version; and (migration
0003) that a version is signed at or after the latest time of its case's history and not after the
database's clock unless it ties that time, that a report is written with its original version, a
version with its PDF and a sign-off of a version with that version, and that a signed-out case's
diagnosis drafts no longer change; and (migration 0004) that a version's sign-off is intact as
core.signoffs.intact() defines it, and its content names its own version, its case's and patient's
numbers, and the sign-off's signer, time and meaning. A version's place in the case's history is
its sequence, after the whole draft history. Migration 0008 checks an addendum's link,
original attribution, unchanged findings and copies against the earlier issues. Migration 0026
checks that the content names the remote site each signer chose.

The content and the PDF hold the patient's identity: both are marked as patient information
(reports.apps). Lists read neither: ReportVersion's and ReportFile's default managers leave them
out, and reports.selectors decides who reads them.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from catalog.models import CODE_HELP, CODE_MAX, CODE_PATTERN, code_format
from core.pdf import MAX_PDF_BYTES
from requisitions.models import Method as ContactMethod

from .call_models import CallEntry as CallEntry

# A version's number: the case number, -R and the version's sequence (S26-000123-R1).
NUMBER_PATTERN = r"^[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
ADDENDUM_TEXT_MAX = 10000
ADDENDUM_RESULTS_MAX = 10000
AMENDMENT_REASON_MAX = 2000
SECTION_CODE_MAX = 100
SECTION_SYSTEM_MAX = 255
SECTION_REASON_MAX = 1000
PRINTED_CALL_LOG = "Printed call log"
REFERRAL_SUMMARY = "Send-out summary"


def version_number(case_number, sequence):
    """The number of the `sequence`th version of the report of case `case_number`."""
    return f"{case_number}-R{sequence}"


class VersionKind(models.TextChoices):
    ORIGINAL = "original", "Original"
    ADDENDUM = "addendum", "Addendum"
    AMENDMENT = "amendment", "Amended report"


class Report(models.Model):
    """The report of one case: made by the case's sign-out, never changed or deleted."""

    case = models.OneToOneField(
        "cases.Case", on_delete=models.PROTECT, related_name="report", editable=False
    )

    class Meta:
        # Written only by reports.services: no model permission to grant, and no admin.
        default_permissions = ()

    def __str__(self):
        return f"Report of case {self.case_id}"


class GynecologyRelease(models.Model):
    """The exact screening, any independent review and the final choice behind an original."""

    # The key is Report.case_id. A named deferred FK in 0020 lets the link
    # precede the report in the same savepoint without changing Report itself.
    case = models.OneToOneField(
        Report,
        to_field="case",
        db_constraint=False,
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="gynecology_release",
        editable=False,
    )
    screen = models.OneToOneField(
        "cytology.GynecologyScreen", on_delete=models.PROTECT, related_name="+", editable=False
    )
    result = models.OneToOneField(
        "cytology.RescreenResult",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )
    decision = models.OneToOneField(
        "cytology.RescreenDecision",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )
    route = models.CharField(max_length=12, editable=False)
    effective_interpretation = models.ForeignKey(
        "catalog.GynecologyChoiceRevision",
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    authority = models.ForeignKey(
        "catalog.GynecologyAuthority",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )

    class Meta:
        default_permissions = ()


class ReportVersionManager(models.Manager):
    """Default queries never load a version's content (patient information); read it with
    `with_content()` where reports.selectors has decided the reader may."""

    def get_queryset(self):
        return super().get_queryset().defer("content")

    def with_content(self):
        return super().get_queryset()


class ReportVersion(models.Model):
    """One signed version of a case's report, kept exactly as it was signed and released."""

    Kind = VersionKind

    report = models.ForeignKey(
        Report, on_delete=models.PROTECT, related_name="versions", editable=False
    )
    # 1 for the original, then one more for each later version of the report.
    sequence = models.PositiveIntegerField(editable=False)
    number = models.CharField("Version", max_length=30, unique=True, editable=False)
    kind = models.CharField(max_length=20, choices=VersionKind.choices, editable=False)
    supplements = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="addenda", null=True, editable=False
    )
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="replaced_by", null=True, editable=False
    )
    amendment_revision = models.OneToOneField(
        "AmendmentRevision",
        on_delete=models.PROTECT,
        related_name="issued_version",
        null=True,
        editable=False,
    )
    # Only the issuing addendum claims the completion. Corrections keep that version.
    further_completion = models.OneToOneField(
        "further_work.Event",
        on_delete=models.PROTECT,
        related_name="issued_version",
        null=True,
        editable=False,
    )
    # The initial summary claims this original once. Its performing locations
    # belong to the original. The reported test belongs to the reviewed dispatch.
    referral_source = models.OneToOneField(
        "referrals.Source",
        on_delete=models.PROTECT,
        related_name="issued_version",
        null=True,
        editable=False,
    )
    referral_dispatch_revision = models.ForeignKey(
        "referrals.DispatchRevision",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )
    # The frozen content as the exact JSON text that was signed (reports.content.canonical:
    # sorted keys, no spaces), so its checksum can be computed again from the stored text.
    content = models.TextField(editable=False)
    content_sha256 = models.CharField("Content SHA-256", max_length=64, editable=False)
    signoff = models.OneToOneField(
        "core.SignOff", on_delete=models.PROTECT, related_name="+", editable=False
    )
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="signed by",
        editable=False,
    )
    # The moment of signing, as the content and the sign-off state it.
    signed_at = models.DateTimeField("Signed", editable=False)
    # Where the signer reviewed it, when away from the laboratory. The content names its code.
    remote_site = models.ForeignKey(
        "RemoteSite",
        on_delete=models.PROTECT,
        related_name="versions",
        null=True,
        editable=False,
    )

    objects = ReportVersionManager()

    class Meta:
        # Following a draft's target or source must also defer the signed content.
        base_manager_name = "objects"
        # Written only by reports.services: no model permission to grant, and no admin.
        default_permissions = ()
        ordering = ["report", "sequence"]
        indexes = [models.Index(fields=["signed_at"], name="report_version_signed_at")]
        constraints = [
            models.UniqueConstraint(fields=["report", "sequence"], name="report_version_once"),
            models.CheckConstraint(condition=Q(sequence__gte=1), name="report_version_sequence"),
            models.CheckConstraint(
                condition=Q(kind__in=VersionKind.values), name="report_version_kind"
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind=VersionKind.AMENDMENT,
                        replaces__isnull=False,
                        amendment_revision__isnull=False,
                        supplements__isnull=True,
                    )
                    | (
                        Q(replaces__isnull=True, amendment_revision__isnull=True)
                        & (
                            Q(kind=VersionKind.ORIGINAL, supplements__isnull=True)
                            | Q(kind=VersionKind.ADDENDUM, supplements__isnull=False)
                        )
                    )
                ),
                name="report_version_links",
            ),
            models.CheckConstraint(
                condition=Q(sequence=1, kind=VersionKind.ORIGINAL)
                | (Q(sequence__gt=1) & ~Q(kind=VersionKind.ORIGINAL)),
                name="report_version_original_first",
                violation_error_message="A report's first version is its original, and only the "
                "first.",
            ),
            models.CheckConstraint(
                condition=Q(number__regex=NUMBER_PATTERN), name="report_version_number_format"
            ),
            models.CheckConstraint(
                condition=Q(content_sha256__regex=SHA256_PATTERN),
                name="report_version_content_sha256",
            ),
        ]

    def __str__(self):
        # Never the content: whatever prints a version shows its number.
        return self.number


class RemoteSite(models.Model):
    """A place away from the laboratory where its pathologists review digital images and data.

    Reports print the code alone. The location can be someone's home, so only those who keep the
    list read it (catalog.permissions). The database keeps every site and its code for good
    (migration 0026): a printed code never comes to mean another record."""

    code = models.CharField(
        max_length=CODE_MAX,
        unique=True,
        validators=[code_format],
        help_text=f"{CODE_HELP} Reports print this code. Leave out names and places.",
    )
    name = models.CharField(
        max_length=120,
        help_text="People see this name with the code when they sign. Leave out the address.",
    )
    location = models.CharField(
        max_length=500,
        help_text="The address the code stands for. Only Laboratory supervisors and "
        "Administrators see it. Reports never print it.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="remote_site_active_name",
                violation_error_message="An active remote site already has this name.",
            ),
            models.CheckConstraint(condition=Q(code__regex=CODE_PATTERN), name="remote_site_code"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="remote_site_name"),
            models.CheckConstraint(condition=Q(location__regex=r"\S"), name="remote_site_location"),
        ]

    def __str__(self):
        return self.code


class SectionCodes(models.Model):
    """The laboratory's own code for each section of a report version's data copy
    (reports.data_copy), as one set. Each save adds the next set and changes none: a set applies to
    the versions signed after it, so the copy of a signed version always carries the same codes.
    The database keeps every set and checks where it starts (migration 0027). The product ships no
    code."""

    revision = models.PositiveIntegerField(unique=True, editable=False)
    # The code system's canonical address. Empty for the laboratory's own codes.
    system = models.CharField(max_length=SECTION_SYSTEM_MAX, blank=True, editable=False)
    # Section key (reports.data_copy.SECTIONS): code. A section without a code is left out.
    codes = models.JSONField(editable=False)
    # The newest report version when the set was saved, 0 for none: it applies to later ones.
    after_version = models.PositiveBigIntegerField(editable=False)
    reason = models.TextField(max_length=SECTION_REASON_MAX, editable=False)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )
    saved_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        default_permissions = ()
        ordering = ["revision"]
        constraints = [
            models.CheckConstraint(condition=Q(revision__gte=1), name="section_codes_revision"),
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="section_codes_reason"),
        ]

    def __str__(self):
        return f"Section codes {self.revision}"


class AmendmentCategory(models.Model):
    """The laboratory's own list. A revision keeps the wording a pathologist selected."""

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
                name="amendment_category_active_name",
                violation_error_message="An active amendment category already has this name.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN), name="amendment_category_code"
            ),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="amendment_category_name"),
        ]

    def __str__(self):
        return self.name


class AmendmentCategoryRevision(models.Model):
    """Saved by PostgreSQL with each category edit, alongside the catalog audit trail."""

    category = models.ForeignKey(
        AmendmentCategory, on_delete=models.PROTECT, related_name="revisions"
    )
    revision = models.PositiveIntegerField()
    code = models.CharField(max_length=CODE_MAX)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField()

    class Meta:
        default_permissions = ()
        ordering = ["category_id", "revision"]
        constraints = [
            models.UniqueConstraint(
                fields=["category", "revision"], name="amendment_category_revision_once"
            )
        ]


class AmendmentDraft(models.Model):
    """One opening per author and target. A replacement ends work on all its drafts."""

    target = models.ForeignKey(
        ReportVersion, on_delete=models.PROTECT, related_name="amendment_drafts"
    )
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    opened_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["target", "opened_by"], name="amendment_target_author_once"
            )
        ]
        indexes = [models.Index(fields=["opened_by", "opened_at"], name="amendment_work_by_author")]


class AmendmentRevisionManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().defer("amendment_values")

    def with_values(self):
        return super().get_queryset()


class AmendmentRevision(models.Model):
    """The author's proposal against one frozen source. The first revision states the reason.

    Later revisions hold the selected changes, including any identifying values. The earlier
    values stay in the protected content of the exact version named by source.
    """

    draft = models.ForeignKey(AmendmentDraft, on_delete=models.PROTECT, related_name="revisions")
    revision = models.PositiveIntegerField()
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField()
    source = models.ForeignKey(ReportVersion, on_delete=models.PROTECT, related_name="+")
    category = models.ForeignKey(AmendmentCategory, on_delete=models.PROTECT, related_name="+")
    category_revision = models.PositiveIntegerField()
    category_code = models.CharField(max_length=CODE_MAX)
    category_name = models.CharField(max_length=120)
    reason = models.TextField(max_length=AMENDMENT_REASON_MAX)
    amendment_values = models.JSONField(editable=False)
    changes = models.JSONField(editable=False)
    has_identity = models.BooleanField(editable=False)
    # Only an explicit change to a local summary names its reviewed evidence.
    # Unrelated revisions leave the existing attribution on the replaced version.
    referral_source = models.ForeignKey(
        "referrals.Source", on_delete=models.PROTECT, related_name="+", null=True, editable=False
    )
    referral_dispatch_revision = models.ForeignKey(
        "referrals.DispatchRevision",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )
    referral_withdrawal = models.ForeignKey(
        "referrals.SourceWithdrawal",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        editable=False,
    )
    # A corrected clock reading keeps the zone used on save and its first occurrence.
    collection_zone = models.CharField(max_length=64, null=True, editable=False)
    collection_instant = models.DateTimeField(null=True, editable=False)

    objects = AmendmentRevisionManager()

    @property
    def correct_call_log(self):
        """This selection has a change label but no editable replacement text."""
        return PRINTED_CALL_LOG in self.changes

    class Meta:
        # The version's link to its final revision also leaves out identifying values.
        base_manager_name = "objects"
        default_permissions = ()
        ordering = ["draft_id", "revision"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "revision"], name="amendment_revision_once"),
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="amendment_reason"),
        ]


class ReportFileManager(models.Manager):
    """Default queries never load the PDF's bytes; read them with `with_pdf()` where
    reports.selectors has decided the reader may."""

    def get_queryset(self):
        return super().get_queryset().defer("pdf")

    def with_pdf(self):
        return super().get_queryset()


class ReportFile(models.Model):
    """The PDF of one version, rendered from its content when it was signed, with its checksum
    and size. Kept in a table of its own, out of every list."""

    version = models.OneToOneField(
        ReportVersion,
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="file",
        editable=False,
    )
    pdf = models.BinaryField(editable=False)
    pdf_sha256 = models.CharField("PDF SHA-256", max_length=64, editable=False)
    size = models.PositiveIntegerField(editable=False)

    objects = ReportFileManager()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gte=1, size__lte=MAX_PDF_BYTES), name="report_file_size"
            ),
            models.CheckConstraint(
                condition=Q(pdf_sha256__regex=SHA256_PATTERN), name="report_file_sha256"
            ),
        ]

    def __str__(self):
        return f"PDF of report version {self.version_id}"


class ReportFollowUp(models.Model):
    """What a signature recorded about the ordering practice and its version (reports.opening):
    whether one of its portal accounts could open it then, and the time staff follow it up from.
    Written in the signing transaction and never changed or deleted (migration 0032). A version
    signed before this was recorded has none, and is never followed up."""

    version = models.OneToOneField(
        ReportVersion,
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="follow_up",
        editable=False,
    )
    could_open = models.BooleanField(editable=False)
    # Empty when the version is not followed up. Otherwise its own signing, or the time of the
    # version it replaces when that was still unopened.
    waits_from = models.DateTimeField(null=True, editable=False)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(could_open=False) | Q(waits_from__isnull=False),
                name="report_follow_up_waits",
            ),
        ]

    def __str__(self):
        return f"Follow-up of report version {self.version_id}"


class DeliveryMethod(models.TextChoices):
    PORTAL = "portal", "Portal"
    PRINT = "print", "Print"
    FAX = "fax", "Fax"


MANUAL_METHODS = (DeliveryMethod.PRINT, DeliveryMethod.FAX)
DELIVERY_REASON_LIMIT = 2000
ENDPOINT_LIMIT = 1000


class _Recipient(models.Model):
    """The exact parties and their display names at selection or release."""

    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="+")
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, related_name="+", null=True
    )
    clinician = models.ForeignKey("clients.Clinician", on_delete=models.PROTECT, related_name="+")
    client_name = models.CharField(max_length=160)
    site_name = models.CharField(max_length=160, blank=True)
    clinician_name = models.CharField(max_length=264)
    method = models.CharField(max_length=10, choices=DeliveryMethod)

    class Meta:
        abstract = True
        default_permissions = ()


class CopyRecipient(_Recipient):
    """One designation, made for this patient and this continuous affiliation only."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="copies")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    affiliation = models.ForeignKey(
        "clients.ClinicianAffiliation", on_delete=models.PROTECT, related_name="+"
    )
    affiliation_revision = models.PositiveIntegerField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField()

    class Meta(_Recipient.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(method__in=DeliveryMethod.values), name="copy_method"
            ),
        ]
        indexes = [
            models.Index(fields=["case", "affiliation", "method"], name="copy_for_affiliation"),
        ]


class CopyWithdrawal(models.Model):
    """Ends a designation without changing its history or any issued version."""

    recipient = models.OneToOneField(
        CopyRecipient, on_delete=models.PROTECT, related_name="withdrawal"
    )
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField()
    reason = models.TextField(max_length=DELIVERY_REASON_LIMIT)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=Q(reason__regex=r"\S"), name="copy_withdrawal_reason")
        ]


class ReportDestination(_Recipient):
    """One version's immutable delivery instruction, separate from the document."""

    version = models.ForeignKey(
        ReportVersion, on_delete=models.PROTECT, related_name="destinations"
    )
    recipient = models.ForeignKey(
        CopyRecipient, on_delete=models.PROTECT, related_name="destinations"
    )

    class Meta(_Recipient.Meta):
        constraints = [
            models.UniqueConstraint(fields=["version", "recipient"], name="report_destination_once")
        ]


class ManualDelivery(models.Model):
    """One recording, correction or void. Only the tip of a destination's chain counts."""

    destination = models.ForeignKey(
        ReportDestination, on_delete=models.PROTECT, related_name="deliveries"
    )
    supersedes = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replacement"
    )
    reason = models.TextField(max_length=DELIVERY_REASON_LIMIT, blank=True)
    voided = models.BooleanField(default=False)
    endpoint = models.TextField(max_length=ENDPOINT_LIMIT, blank=True)
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    sender_name = models.CharField(max_length=320, blank=True)
    sender_roles = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_by_name = models.CharField(max_length=320)
    recorded_by_roles = models.CharField(max_length=200)
    recorded_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["destination"],
                condition=Q(supersedes__isnull=True),
                name="delivery_first_once",
            ),
            models.CheckConstraint(
                condition=Q(supersedes__isnull=True, reason="", voided=False)
                | Q(supersedes__isnull=False, reason__regex=r"\S"),
                name="delivery_correction_reason",
            ),
            models.CheckConstraint(
                condition=Q(
                    voided=True,
                    endpoint="",
                    sender__isnull=True,
                    sender_name="",
                    sender_roles="",
                    sent_at__isnull=True,
                )
                | Q(
                    voided=False,
                    endpoint__regex=r"\S",
                    sender__isnull=False,
                    sender_name__regex=r"\S",
                    sender_roles__regex=r"\S",
                    sent_at__isnull=False,
                    sent_at__lte=models.F("recorded_at"),
                ),
                name="delivery_sent_or_void",
            ),
        ]


class AmendmentContact(models.Model):
    """A private record of telling one person about an error, or a correction or void.

    Sequence counts entries on one issued amendment. Different people and occasions
    can have independent histories. Only the unvoided end of each history counts.
    """

    version = models.ForeignKey(
        ReportVersion, on_delete=models.PROTECT, related_name="amendment_contacts"
    )
    sequence = models.PositiveIntegerField()
    supersedes = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replacement"
    )
    voided = models.BooleanField(default=False)
    reason = models.TextField(max_length=DELIVERY_REASON_LIMIT, blank=True, editable=False)
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    sender_name = models.CharField(max_length=320, blank=True, editable=False)
    recipient = models.ForeignKey(
        "clients.ClientContact", null=True, on_delete=models.PROTECT, related_name="+"
    )
    recipient_revision = models.PositiveIntegerField(null=True)
    recipient_name = models.CharField(max_length=160, blank=True, editable=False)
    method = models.CharField(max_length=16, choices=ContactMethod, blank=True, editable=False)
    occurred_at = models.DateTimeField(null=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_by_name = models.CharField(max_length=320, editable=False)
    recorded_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        ordering = ["version_id", "sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "sequence"], name="amendment_contact_sequence_once"
            ),
            models.CheckConstraint(
                condition=Q(supersedes__isnull=True, reason="", voided=False)
                | Q(supersedes__isnull=False, reason__regex=r"\S"),
                name="amendment_contact_reason",
            ),
            models.CheckConstraint(
                condition=Q(recorded_by_name__regex=r"\S"), name="amendment_contact_recorder"
            ),
            models.CheckConstraint(
                condition=Q(
                    voided=True,
                    sender__isnull=True,
                    sender_name="",
                    recipient__isnull=True,
                    recipient_revision__isnull=True,
                    recipient_name="",
                    method="",
                    occurred_at__isnull=True,
                )
                | Q(
                    voided=False,
                    sender__isnull=False,
                    sender_name__regex=r"\S",
                    recipient__isnull=False,
                    recipient_revision__isnull=False,
                    recipient_name__regex=r"\S",
                    method__in=ContactMethod.values,
                    occurred_at__isnull=False,
                    occurred_at__lte=models.F("recorded_at"),
                ),
                name="amendment_contact_told_or_void",
            ),
        ]
