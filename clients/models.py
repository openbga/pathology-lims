"""Client organizations the laboratory serves, the people the laboratory deals with there, and the
clinicians who order work for them (with their identifiers and the laboratory's identifier
schemes).

A client portal account is an accounts.User whose `client` points here (clients.portal scopes
everything such an account reads). Staff management pages are in clients.views; changes go
through clients.services so each one is audited.
"""

import unicodedata

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower, Trim, Upper
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables


class OrganizationType(models.TextChoices):
    """What kind of client an organization is: general categories of the organizations that send
    work to a pathology laboratory. Patients and cases are feature work."""

    PHYSICIAN_PRACTICE = "physician_practice", "Physician or specialty practice"
    CLINIC = "clinic", "Clinic or health center"
    SURGERY_CENTER = "surgery_center", "Ambulatory surgery center"
    HOSPITAL = "hospital", "Hospital or health system"
    REFERRING_LAB = "referring_lab", "Referring laboratory"
    RESEARCH = "research", "Research or academic institution"
    PUBLIC_HEALTH = "public_health", "Public health or government agency"
    INTERNAL = "internal", "Internal department"
    OTHER = "other", "Other"


class Responsibility(models.TextChoices):
    """What a contact deals with. They route work; they are not a record of legal authority to
    receive results, which stays in the laboratory's procedures and source systems."""

    ORDERING = "ordering", "Ordering and requisitions"
    RESULTS = "results", "Results and reports"
    BILLING = "billing", "Billing"
    LOGISTICS = "logistics", "Supplies, couriers and shipping"
    QUALITY = "quality", "Quality"
    TECHNICAL = "technical", "Technical"
    GENERAL = "general", "General"


class Client(models.Model):
    name = models.CharField(max_length=160)
    organization_type = models.CharField(
        max_length=20, blank=True, choices=OrganizationType.choices
    )
    specialty = models.CharField(
        max_length=80,
        blank=True,
        help_text="The clinical specialty the organization mainly sends work for, if one: "
        "dermatology, gastroenterology, urology, women's health.",
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
        verbose_name="parent organization",
        help_text="A health system, practice group or network this organization belongs to.",
    )
    account_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="owned_clients",
        help_text="The laboratory staff member who looks after the relationship.",
    )
    account_number = models.CharField(
        "Account code",
        max_length=40,
        blank=True,
        help_text="The laboratory's short code for this client. Unique when given.",
    )
    email = models.EmailField(
        "General email", blank=True, help_text="The organization's shared address, if any."
    )
    phone = models.CharField("Main phone", max_length=40, blank=True)
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    notes = models.TextField(blank=True, help_text="Internal notes. Not shown to the client.")
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        verbose_name = "client organization"
        constraints = [
            models.UniqueConstraint(
                fields=["account_number"],
                condition=~models.Q(account_number=""),
                name="client_account_number",
                violation_error_message="Another client organization already uses this account "
                "code.",
            ),
            models.CheckConstraint(
                condition=~models.Q(parent=models.F("pk")),
                name="client_not_own_parent",
                violation_error_message="An organization cannot be its own parent.",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def address_lines(self):
        """Mailing address as display lines; empty when no part is recorded."""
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


class ClientContact(models.Model):
    """A person at a client organization the laboratory deals with. A contact is a record the
    laboratory keeps; it is not a sign-in account (portal accounts are accounts.User)."""

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="contacts")
    name = models.CharField(max_length=160)
    role = models.CharField(
        max_length=80, blank=True, help_text="What the laboratory contacts this person about."
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    responsibilities = ArrayField(
        models.CharField(max_length=20, choices=Responsibility.choices),
        default=list,
        blank=True,
        help_text="What this person deals with. Used to route work; not a record of authority "
        "to receive results.",
    )
    sites = models.ManyToManyField(
        "ClientSite",
        blank=True,
        related_name="contacts",
        verbose_name="sites served",
        help_text="No sites means the whole organization.",
    )
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-is_active", "name", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(email="") | ~models.Q(phone=""),
                name="client_contact_reachable",
                violation_error_message="Give an email address or a phone number.",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.client})"

    def get_responsibilities_display(self):
        labels = dict(Responsibility.choices)
        return [labels.get(code, code) for code in self.responsibilities]


class ClientSite(models.Model):
    """A place a client organization works from or the laboratory serves: a practice office or
    clinic, a hospital or one of its departments, a surgery center, a laboratory, a specimen
    collection site. Portal access can be narrowed to sites. Deactivated, never deleted."""

    class Kind(models.TextChoices):
        OFFICE = "office", "Practice office or clinic"
        HOSPITAL = "hospital", "Hospital or hospital department"
        SURGERY_CENTER = "surgery_center", "Surgery center"
        LABORATORY = "laboratory", "Laboratory"
        COLLECTION_SITE = "collection_site", "Specimen collection site"
        ADMINISTRATIVE = "administrative", "Administrative or billing office"
        OTHER = "other", "Other"

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="sites")
    code = models.CharField(
        "Site code",
        max_length=40,
        blank=True,
        help_text="The laboratory's short code for this site. Unique within the organization "
        "when given.",
    )
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OFFICE)
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField("State, province or region", max_length=80, blank=True)
    postal_code = models.CharField("Postal code", max_length=20, blank=True)
    country = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    instructions = models.TextField(
        blank=True, help_text="Internal instructions. Not shown to the client."
    )
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["client", "-is_active", "name", "pk"]
        verbose_name = "client site"
        constraints = [
            models.UniqueConstraint(
                F("client"),
                Upper("code"),
                condition=~models.Q(code=""),
                name="client_site_code",
                violation_error_message="Another site of this organization already uses this code.",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.client})"


class ReportNoticePreference(models.Model):
    """The portal account's own choice. With no saved choice, notices are on."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        primary_key=True,
        related_name="report_notice_preference",
    )
    enabled = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        default_permissions = ()


class PortalAccess(models.Model):
    """A portal account's access to its organization's cases and signed reports.

    At most one per account. Without a current grant it sees no sites, cases or reports.
    A site grant covers cases at active listed sites. Cases without a site require the
    whole organization. clients.services.set_portal_access checks that the linked contact
    and sites belong to that organization.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="portal_access"
    )
    # The organization this access was granted for. The access applies only while it is still the
    # account's organization (applies_to): an account moved to another organization by any path,
    # even one that bypasses clients.services, keeps no grant from the old one.
    client = models.ForeignKey(
        Client,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="portal_accesses",
        verbose_name="granted for",
    )
    contact = models.ForeignKey(
        ClientContact,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="portal_accesses",
        verbose_name="linked contact",
    )
    whole_organization = models.BooleanField(default=False)
    sites = models.ManyToManyField(ClientSite, blank=True, related_name="portal_accesses")
    # The clinician the account may submit orders for (portal_orders.rights), or None: access to
    # cases and reports alone gives no right to order.
    ordering_clinician = models.ForeignKey(
        "clients.Clinician",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="orders for",
    )
    # When the access ends (accounts.grant_ends): from this moment on, by the database's clock, it
    # grants nothing (clients.portal.current_access). None means until changed. Set with
    # the scope (clients.services.set_portal_access).
    ends_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        verbose_name = "portal access"
        verbose_name_plural = "portal access"

    def __str__(self):
        return f"Portal access of {self.user}"

    def applies_to(self, user):
        """Whether this access is the account's current grant: same account, same organization."""
        return (
            self.user_id == user.pk
            and user.client_id is not None
            and self.client_id == user.client_id
        )


# --- Ordering clinicians and their identifiers --------------------------------------------------
#
# Clinicians are people the laboratory records for the organizations that send it work. Their
# names and contact details are a person's: they stay out of audit payloads, logs and notices
# (clients.clinicians._audited records that they were given or changed). Changes go through
# clients.clinicians, which audits them; the database rules are in migration 0004.

CODE_PATTERN = r"^[A-Z0-9][A-Z0-9_-]*$"
code_format = RegexValidator(
    CODE_PATTERN,
    "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
)
KEY_MAX = 240
NO_LETTER_OR_DIGIT = "An identifier needs at least one letter or digit."
KEY_TOO_LONG = "This identifier is too long to compare. Shorten it."


@sensitive_variables()
def identifier_key(value):
    """An identifier as it is compared, the one rule every path uses (the stored
    ClinicianIdentifier.value_key, search, the duplicate check, the forms): Unicode NFKC
    normalization, case folding (normalized again), then only the characters str.isalnum()
    accepts. So capitals, spaces and punctuation do not matter, full-width digits match ASCII
    digits, and digits of another script stay themselves. The value itself is stored as written."""
    text = unicodedata.normalize("NFKC", value or "")
    text = unicodedata.normalize("NFKC", text.casefold())
    return "".join(character for character in text if character.isalnum())


class IdentifierScheme(models.Model):
    """A kind of identifier the laboratory records for people or cases, from the laboratory's own
    list: a national provider number, a professional registration number, a client's own number.
    Its code never changes once saved; it is retired, not deleted, and a retired scheme stays on
    the identifiers recorded under it. `setup_lab` loads a starter by name (clients.setup); a
    supervisor keeps the list. Each scheme is for clinicians, patients or cases, and never changes
    kind: a patient's identifier is patient information (patients), and a case's is a number
    another system gave it (external_systems)."""

    class Kind(models.TextChoices):
        CLINICIAN = "clinician", "Clinicians"
        PATIENT = "patient", "Patients"
        CASE = "case", "Cases"

    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.CLINICIAN)
    code = models.CharField(
        max_length=20,
        validators=[code_format],
        help_text="A short code that never changes once saved, such as NPN or REG.",
    )
    name = models.CharField(max_length=120)
    description = models.TextField(
        blank=True,
        help_text="Who issues it and how it is written, shown to staff who record one.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["kind", "-is_active", "name", "pk"]
        verbose_name = "identifier scheme"
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "code"],
                name="identifier_scheme_code",
                violation_error_message="Another scheme already uses this code.",
            ),
            models.UniqueConstraint(
                F("kind"),
                Lower("name"),
                name="identifier_scheme_name",
                violation_error_message="Another scheme already has this name.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN),
                name="identifier_scheme_code_format",
                violation_error_message=code_format.message,
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["clinician", "patient", "case"]),
                name="identifier_scheme_kind",
                violation_error_message="Choose a kind from the list.",
            ),
            models.CheckConstraint(
                condition=~Q(name=""),
                name="identifier_scheme_named",
                violation_error_message="Give the scheme a name.",
            ),
        ]

    def __str__(self):
        return self.name


class UrgentContact(models.TextChoices):
    """How the laboratory reaches a clinician first about an urgent finding."""

    PHONE = "phone", "Phone"
    FAX = "fax", "Fax"
    EMAIL = "email", "Email"
    OTHER = "other", "As the note says"


# The urgent contact each choice needs recorded: phone needs the phone number, and so on.
URGENT_NEEDS = {
    UrgentContact.PHONE: ("phone", "Give the phone number to call for urgent findings."),
    UrgentContact.FAX: ("fax", "Give the fax number to send urgent findings to."),
    UrgentContact.EMAIL: ("email", "Give the email address to write to about urgent findings."),
    UrgentContact.OTHER: ("urgent_contact_note", "Say how to reach the clinician."),
}


CLINICIAN_HISTORY_HELP = (
    "Kept in the history as written. Leave out clinicians' names and contact details "
    "and all patient details."
)


class Clinician(models.Model):
    """A clinician who orders work or receives reports for one or more client organizations: a
    record the laboratory keeps, not a sign-in account. Deactivated, never deleted (migration
    0004). Names and contact details are personal: the history records that they were given or
    changed, never the values."""

    family_name = models.CharField(max_length=80)
    given_names = models.CharField(
        max_length=120, blank=True, help_text="Leave blank for a clinician known by one name."
    )
    credentials = models.CharField(
        max_length=60,
        blank=True,
        help_text="As the clinician writes them after their name, such as MD, DO, MBBS or NP.",
    )
    phone = models.CharField(max_length=40, blank=True)
    fax = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    urgent_contact = models.CharField(
        "Urgent findings",
        max_length=10,
        blank=True,
        choices=UrgentContact.choices,
        help_text="How the laboratory reaches the clinician first about an urgent finding.",
    )
    urgent_contact_note = models.CharField(
        "Urgent contact note",
        max_length=200,
        blank=True,
        help_text="When or how to reach them, such as a direct line or the hours to call.",
    )
    notes = models.TextField(blank=True, help_text=CLINICIAN_HISTORY_HELP)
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

    class Meta:
        ordering = ["family_name", "given_names", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(family_name=""),
                name="clinician_family_name",
                violation_error_message="Give the clinician's family name.",
            ),
            models.CheckConstraint(
                condition=Q(urgent_contact__in=["", *UrgentContact.values]),
                name="clinician_urgent_contact",
                violation_error_message="Choose how to reach the clinician from the list.",
            ),
        ]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        """How pages name the clinician: given names, family name and credentials as recorded."""
        name = " ".join(part for part in (self.given_names, self.family_name) if part)
        return f"{name}, {self.credentials}" if self.credentials else name

    @property
    def sort_name(self):
        """The name as lists sort it: family name first."""
        name = ", ".join(part for part in (self.family_name, self.given_names) if part)
        return f"{name} ({self.credentials})" if self.credentials else name

    def clean(self):
        super().clean()
        need = URGENT_NEEDS.get(self.urgent_contact)
        if need and not (getattr(self, need[0]) or "").strip():
            raise ValidationError({need[0]: need[1]})


class IdentifierQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        """Write each identifier's matching key, as save() does, before inserting them."""
        objs = list(objs)
        for obj in objs:
            obj.value_key = identifier_key(obj.value)
        return super().bulk_create(objs, *args, **kwargs)


class ClinicianIdentifier(models.Model):
    """One identifier of a clinician: a scheme from the laboratory's list and the value exactly as
    written, apart from surrounding spaces. The value never changes (migration 0004): a wrong one
    is deactivated, with a reason, and the right one added. `value_key` (identifier_key) is what
    is compared. Two clinicians may hold the same value of a scheme (a client's own number at two
    clients): the service asks for confirmation, the database does not refuse it."""

    clinician = models.ForeignKey(Clinician, on_delete=models.PROTECT, related_name="identifiers")
    scheme = models.ForeignKey(IdentifierScheme, on_delete=models.PROTECT, related_name="+")
    value = models.CharField(
        "Identifier",
        max_length=60,
        help_text="Exactly as written, apart from spaces before or after it. Compared by its "
        "letters and digits only.",
    )
    # The application's rule (identifier_key), written on every save: the database does not
    # classify Unicode, so it checks only that the key is not empty.
    value_key = models.CharField(max_length=KEY_MAX, db_index=True, editable=False)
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

    objects = IdentifierQuerySet.as_manager()

    class Meta:
        ordering = ["-is_active", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["clinician", "scheme", "value_key"],
                condition=Q(is_active=True),
                name="clinician_identifier_active",
                violation_error_message="This clinician already has this identifier.",
            ),
            models.CheckConstraint(
                condition=~Q(value_key=""),
                name="clinician_identifier_value",
                violation_error_message=NO_LETTER_OR_DIGIT,
            ),
            models.CheckConstraint(
                condition=Q(value=Trim("value")),
                name="clinician_identifier_trimmed",
                violation_error_message="Write the identifier without spaces before or after it.",
            ),
        ]

    def __str__(self):
        return f"{self.scheme} {self.value}"

    def save(self, *args, **kwargs):
        self.value_key = identifier_key(self.value)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        key = identifier_key(self.value)
        if self.value and not key:
            raise ValidationError({"value": NO_LETTER_OR_DIGIT})
        if len(key) > KEY_MAX:
            raise ValidationError({"value": KEY_TOO_LONG})
        self.value_key = key


class ClinicianAffiliation(models.Model):
    """Where a clinician works: a client organization, or one of its sites. One row per
    organization and site (no site: the organization as a whole); ended with a reason and
    restored rather than deleted. The site belongs to the organization (migration 0004)."""

    clinician = models.ForeignKey(Clinician, on_delete=models.PROTECT, related_name="affiliations")
    client = models.ForeignKey(
        Client,
        on_delete=models.PROTECT,
        related_name="clinician_affiliations",
        verbose_name="client organization",
    )
    site = models.ForeignKey(
        ClientSite,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="clinician_affiliations",
        help_text="Leave blank when the clinician works for the organization as a whole.",
    )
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

    class Meta:
        ordering = ["-is_active", "client__name", "pk"]
        verbose_name = "clinician's organization"
        constraints = [
            models.UniqueConstraint(
                fields=["clinician", "client", "site"],
                nulls_distinct=False,
                name="clinician_affiliation_once",
                violation_error_message="The clinician is already linked to this organization "
                "and site.",
            ),
        ]

    def __str__(self):
        return f"{self.client} · {self.site.name}" if self.site_id else str(self.client)
