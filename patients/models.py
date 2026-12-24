"""Patients the laboratory receives specimens for, and their identifiers.

A patient (Patient) is numbered once from a counter (PT-000123, core.numbering) and never
renumbered; deactivated, never deleted (migration 0002). Its names, date of birth, address and
phone hold patient information: they are marked in patients.apps (core.patient_information), so
the change history says that they changed and never what they held, and staff see them only with
"Can view patient information", one reveal at a time (patients.views). The sex comes from the
laboratory's list (catalog.SexValue, which holds "unknown" too); the patient number, the sex and
the age worked out from the date of birth are shown to every staff role.

A patient carries any number of identifiers (PatientIdentifier): a scheme from the laboratory's
list (clients.IdentifierScheme of the patient kind), an optional issuer, an optional external system
it comes from (external_systems.ExternalSystem), and the value exactly as written. The value never
changes: a wrong one is deactivated with a reason and the right one added.
Identifiers are compared by clients.models.identifier_key, the one rule every path uses, and a
patient is found by an identifier's exact key only (patients.selectors).

Patient changes are audited by patients.services and patients.merging. A merge moves open cases
and identifiers to the patient kept and links closed cases without changing them. The duplicate
stays inactive with a permanent link to the record kept (Patient.merged_into and PatientMerge).
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now, Trim
from django.utils import timezone

from clients.models import KEY_MAX, NO_LETTER_OR_DIGIT, IdentifierQuerySet, identifier_key
from core.numbering import Counter

NUMBER_PREFIX = "PT-"
NUMBER_PATTERN = r"^PT-[0-9]{6,}$"
NUMBER_DIGITS = 6
IDENTIFIER_MAX = 60
PERSONAL_HELP = (
    "Patient information: shown to staff only with the permission, one reveal at a time. The "
    "history records that it was given or changed, never its value."
)
NAME_FIELDS = ("family_name", "given_names", "other_names")
ADDRESS_FIELDS = ("address_line1", "address_line2", "city", "region", "postal_code", "country")
# The fields that hold a patient's identifying details, marked in patients.apps.
PATIENT_FIELDS = (*NAME_FIELDS, "birth_date", *ADDRESS_FIELDS, "phone")


class PatientNumberCounter(Counter):
    """The last patient number given (core.numbering): one series for the installation."""


def format_number(value):
    """A patient number as printed: PT- and at least six digits."""
    return f"{NUMBER_PREFIX}{value:0{NUMBER_DIGITS}d}"


class Patient(models.Model):
    """One patient. Recorded by accessioning and client services or a supervisor; numbered at the
    commit that records it; deactivated, never deleted (migration 0002)."""

    number = models.CharField("Patient number", max_length=20, unique=True, editable=False)
    family_name = models.CharField(
        "Family name",
        max_length=80,
        blank=True,
        help_text="Leave blank only for a patient recorded by an identifier alone.",
    )
    given_names = models.CharField("Given names", max_length=120, blank=True)
    other_names = models.CharField(
        "Other names",
        max_length=200,
        blank=True,
        help_text="A former name, another spelling or the name the patient uses.",
    )
    birth_date = models.DateField("Date of birth", null=True, blank=True)
    birth_date_estimated = models.BooleanField(
        "Date of birth estimated",
        default=False,
        help_text="The date was worked out from an age, not given.",
    )
    sex = models.ForeignKey(
        "catalog.SexValue", on_delete=models.PROTECT, related_name="+", verbose_name="sex"
    )
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Apartment, building or PO box", max_length=160, blank=True)
    city = models.CharField("City or town", max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    # Set by the demonstration seed only, when it records the patient, and never changed
    # (migration 0002): pages mark such a patient as a demonstration record wherever its number is
    # shown, since its invented name is hidden from most readers.
    is_demonstration = models.BooleanField("Demonstration record", default=False, editable=False)
    is_active = models.BooleanField("Active", default=True)
    # The patient this record was merged into (patients.merging): set once, with its PatientMerge
    # in the same transaction, never to a patient that is itself merged (migration 0003). A merged
    # record stays inactive.
    merged_into = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="merged_from",
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(number__regex=NUMBER_PATTERN),
                name="patient_number_format",
                violation_error_message="A patient number is PT- and at least six digits.",
            ),
            models.CheckConstraint(
                condition=Q(birth_date_estimated=False) | Q(birth_date__isnull=False),
                name="patient_estimate_has_date",
                violation_error_message="An estimated date of birth needs the date.",
            ),
        ]

    def __str__(self):
        # Never a name: whatever prints a patient (an error, a log line, a choice label) shows
        # its number only.
        return self.number or "New patient"

    def address_lines(self):
        """The address as display lines; empty when no part is recorded. Patient information:
        shown only by a reveal."""
        locality = " ".join(
            part
            for part in (
                f"{self.city}," if self.city and (self.region or self.postal_code) else self.city,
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


class PatientIdentifierQuerySet(IdentifierQuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        """Write each identifier's matching keys, as save() does, before inserting them."""
        objs = list(objs)
        for obj in objs:
            obj.issuer_key = identifier_key(obj.issuer)
        return super().bulk_create(objs, *args, **kwargs)

    def same_number(self, identifier):
        """The active identifiers of its patient, other than itself, that `identifier` would
        repeat: the same scheme, issuer and value as compared, from the same external system or
        with either naming none, since one that names none may be the same number. Two that name
        different systems are two identifiers. The database's patient_identifier_active is the
        narrower rule a merge needs: there, naming none is a system of its own."""
        found = self.filter(
            patient_id=identifier.patient_id,
            scheme_id=identifier.scheme_id,
            issuer_key=identifier.issuer_key,
            value_key=identifier.value_key,
            is_active=True,
        ).exclude(pk=identifier.pk)
        if identifier.system_id is not None:
            found = found.filter(models.Q(system_id=identifier.system_id) | models.Q(system=None))
        return found


class PatientIdentifier(models.Model):
    """One identifier of a patient: a patient scheme from the laboratory's list, an optional
    issuer (the organization or authority that gave it), an optional external system (the
    laboratory's other system it comes from) and the value exactly as written, apart
    from surrounding spaces. The scheme, issuer, system and value never change. Only a merge can
    change its patient (migration 0003). A correction (patients.services.correct_identifier)
    deactivates the wrong one with a reason and adds the right one. An identifier is its scheme,
    system, issuer and value, the last two compared by their keys (`issuer_key`, `value_key`:
    clients.models.identifier_key). Two patients may hold the same value of a scheme (numbers from
    two issuers): the service asks for confirmation, the database does not refuse it."""

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="identifiers")
    scheme = models.ForeignKey(
        "clients.IdentifierScheme", on_delete=models.PROTECT, related_name="+"
    )
    issuer = models.CharField(
        max_length=120,
        blank=True,
        help_text="Who gave the identifier, such as the hospital whose record number it is.",
    )
    system = models.ForeignKey(
        "external_systems.ExternalSystem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="patient_identifiers",
        verbose_name="external system",
    )
    value = models.CharField(
        "Identifier",
        max_length=IDENTIFIER_MAX,
        help_text="Exactly as written, apart from spaces before or after it. Compared by its "
        "letters and digits only.",
    )
    # The application's rule (identifier_key), written on every save: the database does not
    # classify Unicode, so it checks only that the key is not empty.
    value_key = models.CharField(max_length=KEY_MAX, db_index=True, editable=False)
    # The issuer as it is compared, by the same rule (identifier_key, written on every save): an
    # identifier's identity on one patient is its scheme, system, issuer and value, the last two
    # compared so.
    issuer_key = models.CharField(max_length=KEY_MAX, blank=True, editable=False)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )

    objects = PatientIdentifierQuerySet.as_manager()

    class Meta:
        ordering = ["-is_active", "pk"]
        constraints = [
            # The issuer and the external system are part of what an identifier is: the same number
            # from two issuers or two systems is two identifiers, and one with no system differs
            # from one that names it, so a merge never loses the system. The issuer and value are
            # compared by identifier_key, written by the application (the database does not
            # classify Unicode); a correction of either, or of the system, replaces the identifier
            # (patients.services.correct_identifier).
            models.UniqueConstraint(
                fields=["patient", "scheme", "system", "issuer_key", "value_key"],
                condition=Q(is_active=True),
                nulls_distinct=False,
                name="patient_identifier_active",
                violation_error_message="This patient already has this identifier from this "
                "issuer.",
            ),
            models.CheckConstraint(
                condition=~Q(value_key=""),
                name="patient_identifier_value",
                violation_error_message=NO_LETTER_OR_DIGIT,
            ),
            models.CheckConstraint(
                condition=Q(value=Trim("value")),
                name="patient_identifier_trimmed",
                violation_error_message="Write the identifier without spaces before or after it.",
            ),
            models.CheckConstraint(
                condition=Q(issuer=Trim("issuer")),
                name="patient_identifier_issuer_trimmed",
                violation_error_message="Write the issuer without spaces before or after it.",
            ),
        ]

    def __str__(self):
        # Never the value, nor any part of it: whatever prints an identifier without knowing who
        # reads it (an error, a log line, a choice label) names its scheme only. Pages show the
        # masked value to holders of the permission through patients.selectors.IdentifierRow.
        return f"{self.scheme} identifier"

    @property
    def masked(self):
        """The value masked (patients.masking.mask): what a holder of the permission sees before
        revealing it."""
        from .masking import mask

        return mask(self.value)

    def save(self, *args, **kwargs):
        self.value_key = identifier_key(self.value)
        self.issuer_key = identifier_key(self.issuer)
        super().save(*args, **kwargs)


class PatientCorrection(models.Model):
    """The identifying details a correction replaced (patients.services.update_patient): the
    patient's details as they stood before it, with the names of the fields it changed. Kept so
    that a corrected value is never lost; its marked fields hold patient information like the
    patient's own (patients.apps), and a holder of the permission reveals them from the patient's
    history, each reveal an access record. The database refuses to change or delete a row
    (migration 0002). The correction's reason and who made it are in its audit event, which names
    the same patient revision."""

    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="corrections")
    # The patient's revision the correction made: the audit event's `after["revision"]`.
    revision = models.PositiveIntegerField()
    changed = models.JSONField(
        default=list, help_text="Names of the fields the correction changed."
    )
    family_name = models.CharField(max_length=80, blank=True)
    given_names = models.CharField(max_length=120, blank=True)
    other_names = models.CharField(max_length=200, blank=True)
    birth_date = models.DateField(null=True, blank=True)
    birth_date_estimated = models.BooleanField(default=False)
    sex = models.ForeignKey(
        "catalog.SexValue", on_delete=models.PROTECT, related_name="+", null=True
    )
    # The sex value's name as it read when the correction was made: a later rename of the value
    # does not change what the correction replaced.
    sex_name = models.CharField(max_length=60, blank=True)
    address_line1 = models.CharField(max_length=160, blank=True)
    address_line2 = models.CharField(max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField(max_length=80, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    corrected_at = models.DateTimeField(default=timezone.now, editable=False)
    corrected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )

    class Meta:
        ordering = ["patient", "revision"]
        constraints = [
            models.UniqueConstraint(
                fields=["patient", "revision"], name="patient_correction_revision"
            ),
        ]

    def __str__(self):
        # Never a value: the patient's number and the revision.
        return f"Correction {self.revision} of {self.patient}"

    def address_lines(self):
        return Patient.address_lines(self)


class PatientMerge(models.Model):
    """One merge of a duplicate record (`merged`) into the record kept (patients.merging), by a
    supervisor with a reason: the merged record's open cases (each moved with its own correction,
    cases.models.CaseCorrection.merge) and its identifiers went under the kept patient, except a
    matching active identifier, which is retired on the merged record. Closed cases keep their
    recorded patient and are linked by number through the merge. The merged record stays inactive
    and linked (Patient.merged_into). Only patient and case numbers identify records here.
    Written once in the merge's transaction, never changed or deleted (migration 0003)."""

    kept = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="merges_kept")
    # A record is merged once.
    merged = models.OneToOneField(Patient, on_delete=models.PROTECT, related_name="merge")
    kept_number = models.CharField(max_length=20)
    merged_number = models.CharField(max_length=20)
    case_numbers = models.JSONField(default=list, blank=True)
    linked_case_numbers = models.JSONField(default=list, blank=True)
    identifiers_moved = models.PositiveIntegerField(default=0)
    identifiers_left = models.PositiveIntegerField(default=0)
    # Narrative, kept as written: its help says not to write a patient's details.
    reason = models.TextField(max_length=2000)
    merged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    merged_by_name = models.CharField(max_length=150, blank=True)
    recorded_at = models.DateTimeField(db_default=Now(), editable=False)
    # Like a case correction, matched by transaction id even after waiting for a lock.
    transaction_id = models.BigIntegerField(
        db_default=models.Func(function="txid_current", output_field=models.BigIntegerField()),
        editable=False,
    )
    request_ref = models.CharField("request ID", max_length=32, blank=True)
    is_demonstration = models.BooleanField(default=False)

    class Meta:
        ordering = ["-recorded_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=~Q(kept=models.F("merged")), name="patient_merge_two_records"
            ),
            models.CheckConstraint(condition=~Q(reason=""), name="patient_merge_reason"),
        ]

    def __str__(self):
        return f"{self.merged_number} merged into {self.kept_number}"
