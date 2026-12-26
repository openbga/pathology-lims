"""The laboratory's reference lists: what cases, parts and patients point at.

Each record keeps a short code that never changes once saved, so the records that name it keep
meaning the same thing and a later code map can point an external terminology at it. A record is
retired (is_active false) instead of deleted: it stays on the records that use it and is not
offered for new ones (catalog.selectors). Staff pages are in catalog.views; every change goes
through catalog.services, which audits it. The database refuses a change of a code and any
deletion (migration 0003).

Two lists mark one value: the default priority (is_default) and the sex value that means unknown
(means_unknown). At most one row carries the mark and that row is active (constraints here);
catalog.services moves the mark and refuses to clear or retire it.
"""

from django.conf import settings
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

CODE_PATTERN = r"^[A-Z0-9][A-Z0-9_-]*$"
CODE_MAX = 20
code_format = RegexValidator(
    CODE_PATTERN,
    "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
)
# A case type's prefix starts its case numbers (S26-000123): one to three capital letters.
PREFIX_PATTERN = r"^[A-Z]{1,3}$"
prefix_format = RegexValidator(PREFIX_PATTERN, "Use one to three capital letters.")
POSITION_MAX = 999
CODE_HELP = (
    "The laboratory's short code. Letters are saved as capitals. It never changes once saved."
)


class SexValue(models.Model):
    """A value of the patient sex list. Exactly one row may mean "unknown" (means_unknown): the
    value given when the sex is not known or not stated, so a patient always names a row."""

    code = models.CharField(
        max_length=CODE_MAX,
        unique=True,
        validators=[code_format],
        help_text=f"{CODE_HELP} For example F, M or U.",
        error_messages={"unique": "Another sex value already uses this code."},
    )
    name = models.CharField(max_length=60, help_text="The name staff see, for example Female.")
    position = models.PositiveSmallIntegerField(
        "Order",
        default=0,
        validators=[MaxValueValidator(POSITION_MAX)],
        help_text="Where the value appears in lists; lower comes first.",
    )
    means_unknown = models.BooleanField(
        "Means unknown",
        default=False,
        help_text="The value used when the patient's sex is not known or not stated. Only one "
        "value is marked.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["position", "name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="sexvalue_active_name",
                violation_error_message="Another active sex value already has this name.",
            ),
            models.UniqueConstraint(
                fields=["means_unknown"],
                condition=Q(means_unknown=True),
                name="sexvalue_one_unknown",
                violation_error_message="Another sex value already means unknown.",
            ),
            models.CheckConstraint(
                condition=Q(means_unknown=False) | Q(is_active=True),
                name="sexvalue_unknown_active",
                violation_error_message="The value that means unknown stays active.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN),
                name="sexvalue_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in "
                "the code.",
            ),
        ]

    def __str__(self):
        return self.name


def _code_field(noun, example):
    return models.CharField(
        max_length=CODE_MAX,
        unique=True,
        validators=[code_format],
        help_text=f"{CODE_HELP} For example {example}.",
        error_messages={"unique": f"Another {noun} already uses this code."},
    )


def _code_format(table, noun):
    return models.CheckConstraint(
        condition=Q(code__regex=CODE_PATTERN),
        name=f"{table}_code_format",
        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
    )


def _active_name(table, noun):
    return models.UniqueConstraint(
        Lower("name"),
        condition=Q(is_active=True),
        name=f"{table}_active_name",
        violation_error_message=f"Another active {noun} already has this name.",
    )


def _position_field():
    return models.PositiveSmallIntegerField(
        "Order",
        default=0,
        validators=[MaxValueValidator(POSITION_MAX)],
        help_text="Where it appears in lists; lower comes first.",
    )


class CaseKind(models.TextChoices):
    """What kind of work a case type's cases are. The workflows a case follows are decided by its
    kind; the laboratory names its own case types of each kind."""

    SURGICAL = "surgical", "Surgical pathology"
    GYN_CYTOLOGY = "gyn_cytology", "Gynecologic cytology"
    NONGYN_CYTOLOGY = "nongyn_cytology", "Non-gynecologic cytology"
    CONSULTATION = "consultation", "Consultation"
    CLINICAL = "clinical", "Clinical pathology"


class CaseType(models.Model):
    """A kind of case the laboratory accessions, with the prefix of its case numbers. The prefix
    is unique among all case types, retired ones included, so a case number never names two
    types; it never changes once a case uses it (catalog.services asks the checks registered in
    catalog.usage)."""

    code = _code_field("case type", "SURG or NONGYN")
    name = models.CharField(
        max_length=80, help_text="The name staff see, for example Surgical pathology."
    )
    kind = models.CharField(
        max_length=20,
        choices=CaseKind.choices,
        help_text="The kind of work its cases are; it decides the steps a case follows.",
    )
    prefix = models.CharField(
        "Case number prefix",
        max_length=3,
        unique=True,
        validators=[prefix_format],
        help_text="One to three capital letters that start its case numbers, for example S for "
        "S26-000123. Never changes once a case uses it.",
        error_messages={"unique": "Another case type already uses this prefix."},
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            _active_name("casetype", "case type"),
            _code_format("casetype", "case type"),
            models.CheckConstraint(
                condition=Q(prefix__regex=PREFIX_PATTERN),
                name="casetype_prefix_format",
                violation_error_message="Use one to three capital letters for the prefix.",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=CaseKind.values),
                name="casetype_kind",
                violation_error_message="Choose a kind from the list.",
            ),
        ]

    def __str__(self):
        return self.name


class Procedure(models.Model):
    """How a specimen was obtained (a punch biopsy, an excision): chosen for each specimen part."""

    code = _code_field("procedure", "PUNCH or EXC")
    name = models.CharField(
        max_length=80, help_text="The name staff see, for example Punch biopsy."
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            _active_name("procedure", "procedure"),
            _code_format("procedure", "procedure"),
        ]

    def __str__(self):
        return self.name


class Fixative(models.Model):
    """What a specimen part arrives in (10% neutral buffered formalin, fresh)."""

    code = _code_field("fixative", "NBF or FRESH")
    name = models.CharField(
        max_length=80, help_text="The name staff see, for example 10% neutral buffered formalin."
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            _active_name("fixative", "fixative"),
            _code_format("fixative", "fixative"),
        ]

    def __str__(self):
        return self.name


class Priority(models.Model):
    """How urgently a case is worked (routine, rush, STAT), in the laboratory's order. One active
    priority is the default for a new case."""

    code = _code_field("priority", "ROUTINE or STAT")
    name = models.CharField(max_length=60, help_text="The name staff see, for example Routine.")
    position = _position_field()
    is_default = models.BooleanField(
        "Default",
        default=False,
        help_text="Chosen for a new case unless someone picks another. One priority is the "
        "default; marking this one moves the mark here.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["position", "name", "pk"]
        verbose_name_plural = "priorities"
        constraints = [
            _active_name("priority", "priority"),
            _code_format("priority", "priority"),
            models.UniqueConstraint(
                fields=["is_default"],
                condition=Q(is_default=True),
                name="priority_one_default",
                violation_error_message="Another priority is already the default.",
            ),
            models.CheckConstraint(
                condition=Q(is_default=False) | Q(is_active=True),
                name="priority_default_active",
                violation_error_message="The default priority stays active. Mark another "
                "priority as the default first.",
            ),
        ]

    def __str__(self):
        return self.name


class StainKind(models.TextChoices):
    """What a stain or procedure of the catalog is."""

    ROUTINE = "routine", "Routine"
    SPECIAL = "special", "Special stain"
    IHC = "ihc", "Immunohistochemistry"
    ISH = "ish", "In situ hybridization"
    OTHER = "other", "Other procedure"


MARKER_KINDS = (StainKind.IHC, StainKind.ISH)
MARKER_FIELDS = ("clone", "supplier", "protocol_note")


class Stain(models.Model):
    """A stain or procedure the laboratory performs on blocks and slides. Every saved change of
    what it is (including its marker details) is kept as a numbered StainRevision that
    never changes, so a slide or an order keeps the revision it was made against
    (catalog.revisions). One active stain is the default for new blocks."""

    code = _code_field("stain", "HE or PAS")
    name = models.CharField(
        max_length=80, help_text="The name staff see, for example Hematoxylin and eosin."
    )
    kind = models.CharField(
        max_length=20, choices=StainKind.choices, help_text="What kind of stain or procedure it is."
    )
    needs_control = models.BooleanField(
        "Needs a control slide",
        default=False,
        help_text="Each run of this stain needs a control slide.",
    )
    note = models.TextField(
        "Note for staff",
        blank=True,
        max_length=2000,
        validators=[MaxLengthValidator(2000)],
        help_text="Optional. What staff should know when they order or perform it. Do not name "
        "a patient here.",
    )
    clone = models.CharField(
        max_length=120,
        blank=True,
        db_default="",
        default="",
        help_text="Optional for IHC and ISH. Leave out patient details.",
    )
    supplier = models.CharField(
        max_length=120,
        blank=True,
        db_default="",
        default="",
        help_text="Optional for IHC and ISH. Leave out patient details.",
    )
    protocol_note = models.CharField(
        max_length=2000,
        blank=True,
        db_default="",
        default="",
        help_text="Optional staff note for IHC and ISH. Leave out patient details.",
    )
    # A restored stain must be reviewed on each panel. A default move has no such effect.
    retirements = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    is_default = models.BooleanField(
        "Default for new blocks",
        default=False,
        help_text="Ordered on a new block unless someone picks another, normally the routine "
        "stain. One stain is the default; marking this one moves the mark here.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            _active_name("stain", "stain"),
            _code_format("stain", "stain"),
            models.CheckConstraint(
                condition=Q(kind__in=MARKER_KINDS) | Q(clone="", supplier="", protocol_note=""),
                name="stain_marker_details",
                violation_error_message=(
                    "Clear the clone, supplier and protocol note before choosing a kind "
                    "other than IHC or ISH."
                ),
            ),
            models.CheckConstraint(
                condition=Q(kind__in=StainKind.values),
                name="stain_kind",
                violation_error_message="Choose a kind from the list.",
            ),
            models.UniqueConstraint(
                fields=["is_default"],
                condition=Q(is_default=True),
                name="stain_one_default",
                violation_error_message="Another stain is already the default.",
            ),
            models.CheckConstraint(
                condition=Q(is_default=False) | Q(is_active=True),
                name="stain_default_active",
                violation_error_message="The default stain stays active. Mark another stain as "
                "the default first.",
            ),
        ]

    def __str__(self):
        return self.name


class StainRevision(models.Model):
    """What a stain was after one saved change, frozen as JSON (catalog.revisions: format
    `pl.stain-revision/1` or `/2`) with its SHA-256. Numbered from 1 for each stain.
    The database refuses any change or deletion (migration 0005)."""

    stain = models.ForeignKey(Stain, on_delete=models.PROTECT, related_name="revisions")
    sequence = models.PositiveIntegerField()
    data = models.JSONField()
    data_sha256 = models.CharField(max_length=64)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["stain", "-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["stain", "sequence"], name="stainrevision_sequence"),
            models.CheckConstraint(
                condition=Q(sequence__gte=1), name="stainrevision_sequence_positive"
            ),
            models.CheckConstraint(
                condition=Q(data_sha256__regex=r"^[0-9a-f]{64}$"), name="stainrevision_sha256"
            ),
        ]

    def __str__(self):
        return f"{self.data.get('stain', {}).get('code', '')} revision {self.sequence}"


class MarkerChoice(models.Model):
    """Laboratory wording that can appear on a signed report."""

    code = _code_field("marker result", "DEMO1")
    name = models.CharField(
        max_length=120,
        help_text="Clients can see this wording on reports. Leave out patient details.",
    )
    position = _position_field()
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["position", "name", "pk"]
        constraints = [
            _active_name("markerchoice", "marker result"),
            _code_format("markerchoice", "marker result"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="markerchoice_name"),
            models.CheckConstraint(
                condition=Q(position__lte=POSITION_MAX), name="markerchoice_position"
            ),
        ]

    def __str__(self):
        return self.name


class MarkerPanel(models.Model):
    """An ordered group of markers. Membership belongs to a particular saved revision."""

    code = _code_field("marker panel", "DEMO2")
    name = models.CharField(
        max_length=120, help_text="The name staff see. Leave out patient details."
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            _active_name("markerpanel", "marker panel"),
            _code_format("markerpanel", "marker panel"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="markerpanel_name"),
        ]

    def __str__(self):
        return self.name


class _CatalogRevision(models.Model):
    """An immutable copy of each edit, including retirement and restoration."""

    sequence = models.PositiveIntegerField()
    code = models.CharField(max_length=CODE_MAX)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField()
    created_at = models.DateTimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField(blank=True)
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        abstract = True

    def __str__(self):
        return self.name


class MarkerChoiceRevision(_CatalogRevision):
    """The exact code and wording available when a result was recorded."""

    choice = models.ForeignKey(MarkerChoice, on_delete=models.PROTECT, related_name="revisions")
    position = models.PositiveSmallIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ["choice_id", "-sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["choice", "sequence"], name="markerchoice_revision_once"
            ),
        ]


class MarkerPanelRevision(_CatalogRevision):
    """The named panel a group of requests uses, including its complete ordered roster."""

    panel = models.ForeignKey(MarkerPanel, on_delete=models.PROTECT, related_name="revisions")
    member_count = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ["panel_id", "-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["panel", "sequence"], name="markerpanel_revision_once"),
            models.CheckConstraint(condition=Q(member_count__gte=1), name="markerpanel_not_empty"),
        ]


class MarkerPanelMember(models.Model):
    """One immutable roster position. A retirement leaves the saved roster intact."""

    panel_revision = models.ForeignKey(
        MarkerPanelRevision, on_delete=models.PROTECT, related_name="members"
    )
    position = models.PositiveIntegerField()
    stain_revision = models.ForeignKey(StainRevision, on_delete=models.PROTECT, related_name="+")
    retirements = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["panel_revision", "position"], name="markerpanel_member_position"
            ),
            models.UniqueConstraint(
                fields=["panel_revision", "stain_revision"], name="markerpanel_member_once"
            ),
            models.CheckConstraint(condition=Q(position__gte=1), name="markerpanel_position"),
        ]


# --- Turnaround: the laboratory's working days and its targets ----------------------------------

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
HOLIDAYS_MAX = 400
TARGET_DAYS_MAX = 90


class WorkingCalendar(models.Model):
    """The laboratory's working days: which days of the week it works, and its holidays. One row,
    or none until a supervisor first saves it (no working week ships: weekends differ by country).
    Turnaround targets count working days on it (cases.turnaround). Holidays are a list of
    {"date": "YYYY-MM-DD", "name": ...} in date order, one per date. Changed through
    catalog.turnaround, which audits each change with its reason; never deleted (migration
    0007)."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    monday = models.BooleanField("Monday", default=False)
    tuesday = models.BooleanField("Tuesday", default=False)
    wednesday = models.BooleanField("Wednesday", default=False)
    thursday = models.BooleanField("Thursday", default=False)
    friday = models.BooleanField("Friday", default=False)
    saturday = models.BooleanField("Saturday", default=False)
    sunday = models.BooleanField("Sunday", default=False)
    holidays = models.JSONField(default=list, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="workingcalendar_one_row"),
            models.CheckConstraint(
                condition=Q(monday=True)
                | Q(tuesday=True)
                | Q(wednesday=True)
                | Q(thursday=True)
                | Q(friday=True)
                | Q(saturday=True)
                | Q(sunday=True),
                name="workingcalendar_a_working_day",
                violation_error_message="Choose at least one working day of the week.",
            ),
        ]

    def __str__(self):
        return "Working days"

    @property
    def name(self):
        return str(self)

    def weekdays(self):
        """The working days of the week as date.weekday() numbers (Monday 0)."""
        return frozenset(i for i, day in enumerate(WEEKDAYS) if getattr(self, day))

    def weekdays_names(self):
        """The working days of the week by name (WEEKDAYS), Monday first."""
        return [day for day in WEEKDAYS if getattr(self, day)]


class StartsFrom(models.TextChoices):
    """The day a turnaround target counts its working days from."""

    RECEIVED = "received", "Receipt"
    COLLECTED = "collected", "Collection"


class TurnaroundTarget(models.Model):
    """How many working days the laboratory allows a case of one case type and priority, counted
    from the day of receipt or of collection: the case is due on the last of those working days
    (cases.turnaround). One active target for each case type and priority; the case type and
    priority never change once saved, and a target is retired, never deleted (migration 0007).
    No target ships: the laboratory sets its own."""

    case_type = models.ForeignKey(
        CaseType, on_delete=models.PROTECT, related_name="+", verbose_name="case type"
    )
    priority = models.ForeignKey(Priority, on_delete=models.PROTECT, related_name="+")
    working_days = models.PositiveSmallIntegerField(
        "Working days",
        validators=[MinValueValidator(1), MaxValueValidator(TARGET_DAYS_MAX)],
        help_text=f"From 1 to {TARGET_DAYS_MAX}. The case is due on this working day after the "
        "start day; the start day itself does not count.",
    )
    starts_from = models.CharField(
        "Counted from",
        max_length=10,
        choices=StartsFrom.choices,
        default=StartsFrom.RECEIVED,
        help_text="The day of receipt or the collection date on the requisition.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["case_type__name", "priority__position", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["case_type", "priority"],
                condition=Q(is_active=True),
                name="turnaroundtarget_one_active",
                violation_error_message="Another active target already covers this case type "
                "and priority. Change that target instead.",
            ),
            models.CheckConstraint(
                condition=Q(working_days__gte=1) & Q(working_days__lte=TARGET_DAYS_MAX),
                name="turnaroundtarget_working_days",
                violation_error_message=f"Give from 1 to {TARGET_DAYS_MAX} working days.",
            ),
            models.CheckConstraint(
                condition=Q(starts_from__in=StartsFrom.values),
                name="turnaroundtarget_starts_from",
                violation_error_message="Choose receipt or collection.",
            ),
        ]

    def __str__(self):
        return f"{self.case_type.name}, {self.priority.name}"

    @property
    def name(self):
        return str(self)


class GynecologyKind(models.TextChoices):
    ADEQUACY = "adequacy", "Adequacy"
    INTERPRETATION = "interpretation", "Interpretation"


class _GynecologyChoiceFields(models.Model):
    kind = models.CharField(max_length=14, choices=GynecologyKind)
    code = models.CharField(max_length=CODE_MAX, validators=[code_format], help_text=CODE_HELP)
    wording = models.CharField(
        max_length=240,
        help_text="Clients can see this wording on reports. Leave out patient details.",
    )
    position = _position_field()
    is_active = models.BooleanField("Active", default=True)
    is_negative = models.BooleanField("Negative", default=False)
    allow_release = models.BooleanField("Allow cytotechnologist release", default=False)
    requires_correlation = models.BooleanField(
        "High-grade or malignant", default=False, db_default=False
    )
    is_unsatisfactory = models.BooleanField("Unsatisfactory", null=True, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.wording


class GynecologyChoice(_GynecologyChoiceFields):
    """One entry in either of the laboratory's two independent screening lists."""

    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["kind", "position", "wording", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "code"],
                name="gynecology_choice_code",
                violation_error_message="This list already contains that code.",
            ),
            models.UniqueConstraint(
                "kind",
                Lower("wording"),
                condition=Q(is_active=True),
                name="gynecology_choice_active_wording",
                violation_error_message="An active choice in this list already has that wording.",
            ),
            _code_format("gynecology_choice", "gynecologic choice"),
            models.CheckConstraint(
                condition=Q(kind__in=GynecologyKind.values), name="gynecology_choice_kind"
            ),
            models.CheckConstraint(
                condition=Q(position__lte=POSITION_MAX), name="gynecology_choice_position"
            ),
            models.CheckConstraint(
                condition=Q(kind=GynecologyKind.INTERPRETATION) | Q(is_negative=False),
                name="gynecology_choice_negative",
                violation_error_message="Only an interpretation can be marked negative.",
            ),
            models.CheckConstraint(
                condition=Q(is_negative=True) | Q(allow_release=False),
                name="gynecology_choice_release",
                violation_error_message="Only a negative interpretation can allow release.",
            ),
            models.CheckConstraint(
                condition=Q(requires_correlation=False)
                | Q(kind=GynecologyKind.INTERPRETATION, is_negative=False, allow_release=False),
                name="gynecology_choice_correlation",
                violation_error_message=(
                    "Only an interpretation without Negative or Allow cytotechnologist release "
                    "can be marked high-grade or malignant."
                ),
            ),
            models.CheckConstraint(
                condition=Q(is_unsatisfactory__isnull=True) | Q(kind=GynecologyKind.INTERPRETATION),
                name="gynecology_choice_unsatisfactory_kind",
                violation_error_message="Leave Unsatisfactory set to Unclassified for adequacy.",
            ),
            models.CheckConstraint(
                condition=Q(is_unsatisfactory__isnull=True)
                | Q(is_unsatisfactory=False)
                | Q(is_negative=False, allow_release=False, requires_correlation=False),
                name="gynecology_choice_unsatisfactory_flags",
                violation_error_message=(
                    "To choose Yes for Unsatisfactory, clear Negative, Allow cytotechnologist "
                    "release and High-grade or malignant."
                ),
            ),
        ]


class _GynecologyChange(models.Model):
    sequence = models.PositiveIntegerField()
    created_at = models.DateTimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField(blank=True)
    audit_event = models.OneToOneField(
        "core.AuditEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        abstract = True


class GynecologyChoiceRevision(_GynecologyChoiceFields, _GynecologyChange):
    """The exact wording, classification and release settings of one saved choice."""

    choice = models.ForeignKey(GynecologyChoice, on_delete=models.PROTECT, related_name="revisions")

    class Meta:
        default_permissions = ()
        ordering = ["choice_id", "-sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["choice", "sequence"], name="gynecology_choice_revision_once"
            ),
        ]


class GynecologyAuthority(_GynecologyChange):
    """An explicit personal grant or withdrawal, preserved across account changes."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    previous = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="successor"
    )
    granted = models.BooleanField()
    reason = models.TextField()

    class Meta:
        default_permissions = ()
        ordering = ["user_id", "-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["user", "sequence"], name="gynecology_authority_once"),
        ]


class ReportTemplate(models.Model):
    """A laboratory-authored template with a permanent code and numbered versions."""

    code = _code_field("report template", "DEMO")
    name = models.CharField(
        max_length=120, help_text="The name staff see. Leave out patient details."
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        default_permissions = ()
        ordering = ["name", "pk"]
        constraints = [
            _active_name("reporttemplate", "report template"),
            _code_format("reporttemplate", "report template"),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="reporttemplate_name"),
        ]

    def __str__(self):
        return self.name


class ReportTemplateRevision(_CatalogRevision):
    """The complete ordered definition and reviewed scope, including on retirement."""

    template = models.ForeignKey(ReportTemplate, on_delete=models.PROTECT, related_name="revisions")
    data = models.JSONField()
    data_sha256 = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        ordering = ["template_id", "-sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["template", "sequence"], name="reporttemplate_revision_once"
            ),
            models.CheckConstraint(
                condition=Q(data_sha256__regex=r"^[0-9a-f]{64}$"), name="reporttemplate_sha256"
            ),
        ]


# The clinical test catalog, kept in its own module beside these lists.
from .clinical_models import (  # noqa: E402, F401
    AgeUnit,
    ClinicalSection,
    ClinicalTest,
    ClinicalTestVersion,
    ReferenceInterval,
    ResultField,
    ResultKind,
    SpecimenType,
    Unit,
)
