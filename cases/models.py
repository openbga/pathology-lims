"""Cases and their specimen parts, as accessioning records them.

A case (Case) is opened by accessioning and client services or a supervisor when the specimens
arrive. It takes its number at once from its case type (cases.numbering: the type's prefix, the
two-digit year of the accessioning day in the laboratory's time zone, a hyphen and a six-digit
sequence that starts again each year, S26-000123) and keeps it for good; a number is never given
twice. It records what the requisition says (the patient, the client organization and site, the
ordering clinician, the submitter's reference, the collection date and time, the clinical history
and diagnosis and the diagnosis codes as written) and the receipt (when, by whom and how). It keeps
the patient's sex and age on the collection day as they stood when it was accessioned: a copy,
fixed at accession. The case shows the collection-year range. Revealing the clinical age requires
the patient-information capability and leaves a patient access record.

Its parts (Part) are lettered in the order they are recorded, A to Z, then AA, AB and on, and keep
their letter for good: every later record (a block, a slide) names the part it belongs to.

A part of a clinical case is a specimen of a type from the laboratory's clinical tests catalog
(ClinicalSpecimen): it has containers and may name a site, and has none of the tissue details.

A case's status is worked out from its parts (cases.status), never stored. Nothing here is deleted,
and a case's number and type and a part's case and letter never change: the database refuses it
(migration 0002). Every change goes through cases.services, which audits it.

Corrections (CaseCorrection, cases.corrections) change a case's details, a part's, the patient it
names (a move) or cancel it, each with a reason, and keep what they replaced: the record is never
changed or deleted, and the patient, the collection day and the copied sex and age change only
with a correction recorded in the same transaction (migration 0003).
"""

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.numbering import Counter


class TransactionId(models.Func):
    """The id of the database transaction that writes a row (txid_current(): the top-level
    transaction's, savepoints included): what the database's rules match a correction to the case
    change it allows by (migration 0003)."""

    template = "txid_current()"
    output_field = models.BigIntegerField()


# A case number: the case type's prefix (one to three capital letters), two digits of the year, a
# hyphen and at least six digits of sequence.
NUMBER_PATTERN = r"^[A-Z]{1,3}[0-9]{2}-[0-9]{6,}$"
NUMBER_DIGITS = 6
# A part's letter: A to Z, then AA to ZZ.
DESIGNATOR_PATTERN = r"^[A-Z]{1,2}$"
MAX_PARTS = 702  # ZZ

NARRATIVE_HELP = (
    "Kept as written and shown in the change history. Do not repeat the patient's name or "
    "identifiers here."
)


class ReceivedVia(models.TextChoices):
    """How the specimens reached the laboratory."""

    COURIER = "courier", "Courier"
    MAIL = "mail", "Mail or parcel service"
    HAND = "hand", "Hand delivery"
    INTERNAL = "internal", "Internal transport"


class AgeUnit(models.TextChoices):
    YEARS = "years", "years"
    MONTHS = "months", "months"
    DAYS = "days", "days"


class Laterality(models.TextChoices):
    """The side of the body a part comes from, where the requisition gives it."""

    LEFT = "left", "Left"
    RIGHT = "right", "Right"
    BOTH = "both", "Both sides"
    MIDLINE = "midline", "Midline"
    NOT_APPLICABLE = "not_applicable", "Not applicable"


def case_label(number, is_demonstration):
    return number + (" (demonstration)" if is_demonstration else "")


class CaseNumberCounter(Counter):
    """The last case number given in each series (core.numbering): one series per case number
    prefix and two-digit year, keyed "<prefix><yy>" (S26)."""


class Case(models.Model):
    """One case: what arrived together for one patient from one client organization."""

    number = models.CharField("Case number", max_length=20, unique=True, editable=False)
    case_type = models.ForeignKey(
        "catalog.CaseType", on_delete=models.PROTECT, related_name="+", verbose_name="case type"
    )
    # The number's year (in full) and sequence, as the number holds them.
    year = models.PositiveSmallIntegerField(editable=False)
    sequence = models.PositiveIntegerField(editable=False)
    submission_id = models.UUIDField(unique=True, editable=False)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="cases")
    # Frozen at accession. The insert trigger verifies the sex and range and fills the clinical age.
    sex_at_collection = models.ForeignKey(
        "catalog.SexValue",
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="sex",
        editable=False,
    )
    sex_label = models.CharField(max_length=120, editable=False)
    # Upper bound of the collection-year age range shown on every ordinary read.
    age_range_upper_years = models.PositiveSmallIntegerField(null=True, editable=False)
    age_value = models.PositiveSmallIntegerField(null=True, editable=False)
    age_unit = models.CharField(max_length=6, choices=AgeUnit, blank=True, editable=False)
    age_estimated = models.BooleanField(default=False, editable=False)
    client = models.ForeignKey(
        "clients.Client",
        on_delete=models.PROTECT,
        related_name="cases",
        verbose_name="client organization",
    )
    site = models.ForeignKey(
        "clients.ClientSite",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cases",
        help_text="The organization's site the specimens came from, where the requisition "
        "names one.",
    )
    ordering_clinician = models.ForeignKey(
        "clients.Clinician",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ordered_cases",
        verbose_name="ordering clinician",
        help_text="One of the organization's clinicians. Leave blank when the requisition names "
        "none.",
    )
    submitter_reference = models.CharField(
        "Submitter's reference",
        max_length=60,
        blank=True,
        help_text="The client's own number for this request, as written on the requisition.",
    )
    priority = models.ForeignKey("catalog.Priority", on_delete=models.PROTECT, related_name="+")
    collected_on = models.DateField(
        "Collection date", help_text="The day the specimens were collected."
    )
    collected_time = models.TimeField(
        "Collection time",
        null=True,
        blank=True,
        help_text="Where the requisition gives it, in the laboratory's time, as HH:MM.",
    )
    received_at = models.DateTimeField(
        "Received", help_text="When the specimens reached the laboratory."
    )
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="received by",
    )
    received_via = models.CharField("Received by way of", max_length=20, choices=ReceivedVia)
    clinical_history = models.TextField(
        "Clinical history", blank=True, max_length=4000, help_text=NARRATIVE_HELP
    )
    clinical_diagnosis = models.TextField(
        "Clinical diagnosis", blank=True, max_length=1000, help_text=NARRATIVE_HELP
    )
    requisition_codes = models.CharField(
        "Diagnosis codes on the requisition",
        max_length=400,
        blank=True,
        help_text="As written on the requisition, separated as it separates them. Codes are not "
        "checked against any code set.",
    )
    # Set by the demonstration seed only, when it accessions the case, and never changed
    # (migration 0002): pages mark it as a demonstration record wherever its number is shown.
    is_demonstration = models.BooleanField("Demonstration record", default=False, editable=False)
    # When the case was cancelled (cases.corrections.cancel_case), with its correction record:
    # set once and never cleared (migration 0003). A cancelled case keeps its number and records,
    # and leaves every list of work (cases.selectors.readable_cases).
    cancelled_at = models.DateTimeField("Cancelled", null=True, blank=True, editable=False)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField("Accessioned", default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        editable=False,
        related_name="+",
        verbose_name="accessioned by",
    )

    class Meta:
        ordering = ["-received_at", "-pk"]
        indexes = [models.Index(fields=["received_at"], name="case_received_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(number__regex=NUMBER_PATTERN),
                name="case_number_format",
                violation_error_message="A case number is a prefix, two digits of the year, a "
                "hyphen and at least six digits.",
            ),
            models.UniqueConstraint(
                fields=["case_type", "year", "sequence"], name="case_number_once"
            ),
            models.CheckConstraint(condition=Q(sequence__gte=1), name="case_sequence_positive"),
            models.CheckConstraint(
                # An estimated calendar-year range can exist without a clinical age.
                condition=Q(age_value__isnull=True, age_unit="")
                | (Q(age_value__isnull=False, age_unit__in=AgeUnit.values)),
                name="case_age_whole",
                violation_error_message="An age is recorded with its value and unit.",
            ),
            models.CheckConstraint(
                condition=Q(received_via__in=ReceivedVia.values),
                name="case_received_via",
                violation_error_message="Choose how the specimens arrived from the list.",
            ),
        ]

    def __str__(self):
        # Never the patient: whatever prints a case (an error, a log line, a choice label) shows
        # its number and any demonstration mark.
        return case_label(self.number or "New case", self.is_demonstration)


class Part(models.Model):
    """A permanent letter within a case. A consultation group containing only
    received blocks or slides has no physical container of its own."""

    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="parts")
    sequence = models.PositiveSmallIntegerField(editable=False)
    designator = models.CharField("Part", max_length=2, editable=False)
    container_label = models.CharField(
        "Container label",
        max_length=120,
        blank=True,
        help_text="As written on the container when it arrived.",
    )
    site_text = models.CharField(
        "Site",
        max_length=200,
        help_text="The specimen's site as the requisition or container writes it, for example "
        "skin of left forearm.",
    )
    laterality = models.CharField(
        max_length=20, choices=Laterality, blank=True, help_text="Where the requisition gives it."
    )
    # Ordinary parts still require these fields. The database checks the route when a consultation
    # omits a fact the sender did not supply, and refuses them on a clinical specimen.
    procedure = models.ForeignKey(
        "catalog.Procedure", on_delete=models.PROTECT, related_name="+", null=True
    )
    fixative = models.ForeignKey(
        "catalog.Fixative", on_delete=models.PROTECT, related_name="+", null=True
    )
    containers = models.PositiveSmallIntegerField(
        default=1,
        null=True,
        validators=[MinValueValidator(1)],
        help_text="How many containers this part arrived in.",
    )
    pieces = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="How many pieces of tissue, where the requisition or container says.",
    )
    removed_at = models.DateTimeField(
        "Removed from the patient",
        null=True,
        blank=True,
        help_text="Where given: when the tissue was taken out, in the laboratory's time.",
    )
    fixed_at = models.DateTimeField(
        "Placed in fixative",
        null=True,
        blank=True,
        help_text="Where given: when the tissue went into the fixative.",
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, editable=False, related_name="+"
    )

    class Meta:
        ordering = ["case", "sequence"]
        constraints = [
            models.UniqueConstraint(fields=["case", "sequence"], name="part_sequence_once"),
            models.UniqueConstraint(fields=["case", "designator"], name="part_designator_once"),
            models.CheckConstraint(
                condition=Q(sequence__gte=1) & Q(sequence__lte=MAX_PARTS),
                name="part_sequence_range",
            ),
            models.CheckConstraint(
                condition=Q(designator__regex=DESIGNATOR_PATTERN),
                name="part_designator_format",
            ),
            models.CheckConstraint(
                condition=Q(containers__gte=1),
                name="part_containers_range",
            ),
            models.CheckConstraint(
                condition=Q(pieces__isnull=True) | Q(pieces__gte=1),
                name="part_pieces_range",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True)
                | Q(fixed_at__isnull=True)
                | Q(fixed_at__gte=F("removed_at")),
                name="part_fixed_after_removed",
                violation_error_message="The tissue went into fixative after it was removed.",
            ),
            models.CheckConstraint(
                condition=Q(laterality="") | Q(laterality__in=Laterality.values),
                name="part_laterality",
            ),
        ]

    def __str__(self):
        return self.designator or "New part"

    @property
    def label(self):
        """The part's readable identifier: the case number and its letter (S26-000123-A)."""
        return f"{self.case.number}-{self.designator}"


def designator_for(sequence):
    """The letter of the `sequence`th part (1: A, 26: Z, 27: AA, 702: ZZ)."""
    if (
        not isinstance(sequence, int)
        or isinstance(sequence, bool)
        or not 1 <= sequence <= MAX_PARTS
    ):
        raise ValueError("A part's position is a whole number from 1 to 702.")
    if sequence <= 26:
        return chr(64 + sequence)
    first, second = divmod(sequence - 27, 26)
    return chr(65 + first) + chr(65 + second)


class ClinicalSpecimen(models.Model):
    """What a part of a clinical case is: its specimen type, from the laboratory's own list.
    Every part of a clinical case has one, written with the part, and no other part does. The type
    changes only with a part correction recorded in the same transaction (migration 0008)."""

    part = models.OneToOneField(
        Part, on_delete=models.PROTECT, primary_key=True, related_name="clinical_specimen"
    )
    specimen_type = models.ForeignKey(
        "catalog.SpecimenType", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        # Written only by cases.services and cases.corrections: no model permission to grant.
        default_permissions = ()

    def __str__(self):
        return f"Specimen of part {self.part_id}"


class CorrectionKind(models.TextChoices):
    DETAILS = "details", "Case details corrected"
    PART = "part", "Part corrected"
    CANCEL = "cancel", "Case cancelled"
    MOVE = "move", "Case moved to another patient"


class CaseCorrection(models.Model):
    """One correction of a case (cases.corrections): what it changed, what it replaced, why, who
    and when. `before` and `after` hold the values of the fields it changed as the history shows
    them (records by id and by their label as they read then), never a value that is patient
    information: a part's container label and the clinical age it replaced are kept in their own
    marked columns (core.patient_information, cases.apps), and the current ones are on the case
    and its parts. A move names the patient the case was moved from and to. Written once: the
    database refuses to change or delete a row (migration 0003)."""

    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="corrections")
    part = models.ForeignKey(
        Part, on_delete=models.PROTECT, null=True, blank=True, related_name="corrections"
    )
    kind = models.CharField(max_length=12, choices=CorrectionKind)
    fields = models.JSONField(default=list, blank=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    previous_container_label = models.CharField(max_length=120, blank=True)
    previous_age_value = models.PositiveSmallIntegerField(null=True, blank=True)
    previous_age_unit = models.CharField(max_length=6, choices=AgeUnit, blank=True)
    from_patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    to_patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    # The merge of patient records this move was part of (patients.merging), when it was one.
    merge = models.ForeignKey(
        "patients.PatientMerge",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="case_moves",
    )
    reason = models.TextField(max_length=2000, help_text=NARRATIVE_HELP)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # When the change was made: one reading of the database's clock after the case's lock, never
    # before the case's last recorded event or correction (cases.corrections._next_in_history).
    recorded_at = models.DateTimeField()
    # Its place in its case's history (1, 2, ...): the order the case's lock gave the changes.
    sequence = models.PositiveIntegerField(editable=False)
    # The transaction that recorded it: the case's own change in that transaction is allowed by it
    # (migration 0003).
    transaction_id = models.BigIntegerField(db_default=TransactionId(), editable=False)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by cases.corrections: no model permission to grant, and no admin.
        default_permissions = ()
        ordering = ["case", "sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["case", "sequence"], name="case_correction_sequence_once"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=CorrectionKind.values), name="case_correction_kind"
            ),
            models.CheckConstraint(condition=~Q(reason=""), name="case_correction_reason"),
            models.CheckConstraint(
                condition=Q(merge__isnull=True) | Q(kind=CorrectionKind.MOVE),
                name="case_correction_merge_is_a_move",
            ),
            models.CheckConstraint(
                condition=(Q(kind=CorrectionKind.PART) & Q(part__isnull=False))
                | (~Q(kind=CorrectionKind.PART) & Q(part__isnull=True)),
                name="case_correction_part",
            ),
            models.CheckConstraint(
                condition=(
                    Q(kind=CorrectionKind.MOVE)
                    & Q(from_patient__isnull=False)
                    & Q(to_patient__isnull=False)
                    & ~Q(from_patient=F("to_patient"))
                )
                | (
                    ~Q(kind=CorrectionKind.MOVE)
                    & Q(from_patient__isnull=True)
                    & Q(to_patient__isnull=True)
                ),
                name="case_correction_move",
            ),
            models.CheckConstraint(
                condition=Q(previous_age_value__isnull=True, previous_age_unit="")
                | Q(previous_age_value__isnull=False, previous_age_unit__in=AgeUnit.values),
                name="case_correction_age_whole",
            ),
        ]

    def __str__(self):
        # Never a patient or a value: the case's number and what was done.
        return f"{self.get_kind_display()} on {self.case.number}"


class StageChange(models.Model):
    """A stage a case reached before it was signed or cancelled, and when (cases.stages). The
    change that moved the case names who made it in its own audit event. A case accessioned before
    this history existed has no rows."""

    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="stage_changes")
    stage = models.CharField(max_length=30)  # a code registered in cases.status
    reached_at = models.DateTimeField()
    # The stage the case left. Null only for the first, recorded at accession.
    previous = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="next"
    )

    class Meta:
        # Written only by cases.stages: no model permission to grant, and no admin.
        default_permissions = ()
        ordering = ["case", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["case"],
                condition=Q(previous__isnull=True),
                name="case_stage_history_starts_once",
            ),
        ]

    def __str__(self):
        return f"{self.stage} on {self.case.number}"
