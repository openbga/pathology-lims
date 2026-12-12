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
addenda can supplement the same version without changing any earlier findings.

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
original attribution, unchanged findings and copies against the earlier issues.

The content and the PDF hold the patient's identity: both are marked as patient information
(reports.apps). Lists read neither: ReportVersion's and ReportFile's default managers leave them
out, and reports.selectors decides who reads them.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.pdf import MAX_PDF_BYTES

# A version's number: the case number, -R and the version's sequence (S26-000123-R1).
NUMBER_PATTERN = r"^[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
ADDENDUM_TEXT_MAX = 10000
ADDENDUM_RESULTS_MAX = 10000


def version_number(case_number, sequence):
    """The number of the `sequence`th version of the report of case `case_number`."""
    return f"{case_number}-R{sequence}"


class VersionKind(models.TextChoices):
    ORIGINAL = "original", "Original"
    ADDENDUM = "addendum", "Addendum"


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

    objects = ReportVersionManager()

    class Meta:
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
