"""Surgical pathology orders a client submits in the portal, before the specimens arrive.

An order (PortalOrder) is the original request: who submitted it and when, the patient as the
practice wrote them, the examination asked for, the specimens and how they were collected. It takes
a request number of its own (RQ-000123, core.numbering) and never a case number: a case is numbered
when accessioning receives the specimens. The names and address of the organization, site and
clinician are kept as they read when it was submitted, so the requisition prints the same later.
It names no patients.Patient: accessioning decides who the patient is from the specimens and the
requisition.

A case accessioned from an order is linked to it by an OrderAccession (portal_orders.accession), and
so is a case accessioned without it and linked afterwards, which an OrderUnlinking can undo
(portal_orders.linking). The order itself never changes, so what the practice wrote stays beside
what accessioning recorded.
An order that will not be accessioned is closed, and can be reopened: an OrderClosing and an
OrderReopening beside it (portal_orders.closing).

An order is written once by portal_orders.services; the database refuses to change or delete it
(migration 0002). Who may read it is portal_orders.rights (the portal) and
portal_orders.permissions (staff).
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from cases.models import NARRATIVE_HELP, Laterality
from core.numbering import Counter

NUMBER_PATTERN = r"^RQ-[0-9]{6,}$"
# The number in an address (portal_orders.urls, clients.portal_urls).
NUMBER_ROUTE = r"(?P<number>RQ-[0-9]{6,17})"
MAX_SPECIMENS = 50
SOURCE_LIMIT = 200
REASON_MAX = 1000
# What identifies the patient, marked in portal_orders.apps (core.patient_information).
MARKED = ("family_name", "given_names", "birth_date", "patient_identifier")


def format_number(value):
    """A request number as printed: RQ- and at least six digits."""
    return f"RQ-{value:06d}"


class PortalOrderCounter(Counter):
    """The last request number given: one series for the installation."""


class PortalOrder(models.Model):
    number = models.CharField("Request number", max_length=20, unique=True, editable=False)
    submission_id = models.UUIDField(unique=True, editable=False)
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="+")
    site = models.ForeignKey(
        "clients.ClientSite", on_delete=models.PROTECT, null=True, related_name="+"
    )
    ordering_clinician = models.ForeignKey(
        "clients.Clinician", on_delete=models.PROTECT, related_name="+"
    )
    # As they read when the order was submitted.
    client_name = models.CharField(max_length=160)
    site_name = models.CharField(max_length=160, blank=True)
    client_address = models.TextField(blank=True)
    client_phone = models.CharField(max_length=40, blank=True)
    clinician_name = models.CharField(max_length=300)
    clinician_phone = models.CharField(max_length=40, blank=True)

    family_name = models.CharField("Family name", max_length=80)
    given_names = models.CharField("Given names", max_length=120, blank=True)
    birth_date = models.DateField("Date of birth", null=True, blank=True)
    sex = models.ForeignKey("catalog.SexValue", on_delete=models.PROTECT, related_name="+")
    sex_name = models.CharField(max_length=60)
    patient_identifier = models.CharField("Your patient number", max_length=60, blank=True)

    submitter_reference = models.CharField("Your reference", max_length=60, blank=True)
    requested_examination = models.CharField("Examination requested", max_length=400)
    # [{"source", "laterality", "containers"}, ...] in the order the practice listed them.
    specimens = models.JSONField()
    collected_on = models.DateField("Collection date")
    collected_time = models.TimeField("Collection time", null=True, blank=True)
    clinical_history = models.TextField(
        "Clinical history", blank=True, max_length=4000, help_text=NARRATIVE_HELP
    )
    clinical_diagnosis = models.TextField(
        "Clinical diagnosis", blank=True, max_length=1000, help_text=NARRATIVE_HELP
    )
    diagnosis_codes = models.CharField("Diagnosis codes", max_length=400, blank=True)

    submitted_at = models.DateTimeField("Submitted", db_default=Now(), editable=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Set by the demonstration seed only.
    is_demonstration = models.BooleanField("Demonstration record", default=False, editable=False)

    class Meta:
        # Written only by portal_orders.services: no model permission to grant, and no admin.
        default_permissions = ()
        ordering = ["-submitted_at", "-pk"]
        indexes = [
            models.Index(fields=["client", "ordering_clinician"], name="portal_order_scope_idx"),
            models.Index(fields=["-submitted_at", "-id"], name="portal_order_recent_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(number__regex=NUMBER_PATTERN), name="portal_order_number_format"
            ),
            models.CheckConstraint(condition=~Q(family_name=""), name="portal_order_named"),
            models.CheckConstraint(
                condition=Q(birth_date__isnull=False) | ~Q(patient_identifier=""),
                name="portal_order_patient_identified",
            ),
        ]

    def __str__(self):
        # Never the patient: whatever prints an order shows its number and any demonstration mark.
        return self.number + (" (demonstration)" if self.is_demonstration else "")

    @property
    def specimen_rows(self):
        """The specimens as pages and the requisition show them, numbered from 1."""
        sides = dict(Laterality.choices)
        return [
            {**row, "number": number, "side": sides.get(row["laterality"], "")}
            for number, row in enumerate(self.specimens, start=1)
        ]

    @property
    def patient_name(self):
        return ", ".join(part for part in (self.family_name, self.given_names) if part)


class OrderAccession(models.Model):
    """The case of an order. An order has at most one that is not cancelled: once that case is
    cancelled, the order can be accessioned or linked again. Written with a case accessioned from
    the order, without a reason, or for a case accessioned without it, with the reason staff gave
    (portal_orders.linking). Only the second kind is ever removed (OrderUnlinking). Never changed
    or deleted (migrations 0004 and 0008)."""

    order = models.ForeignKey(PortalOrder, on_delete=models.PROTECT, related_name="accessions")
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="order_links")
    # Who compared the patient and the containers with the order, and accessioned or linked the
    # case, and when.
    accessioned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    accessioned_at = models.DateTimeField(db_default=Now(), editable=False)
    # Why a case accessioned without the order was linked to it. Blank for a case accessioned from
    # the order, also as the database's default: the release before this one writes no reason.
    reason = models.TextField(
        max_length=REASON_MAX, blank=True, default="", db_default="", help_text=NARRATIVE_HELP
    )

    class Meta:
        default_permissions = ()
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason="") | Q(reason__regex=r"\S"), name="portal_order_link_reason"
            )
        ]

    @classmethod
    def kept(cls):
        """The links nobody removed, of cancelled cases too."""
        return cls.objects.filter(removal__isnull=True)

    @property
    def made_afterwards(self):
        return bool(self.reason)


class OrderUnlinking(models.Model):
    """Why a case was not the order's after all: one for each link it ends, which was made
    afterwards and whose case is not cancelled. Never changed or deleted (migration 0008)."""

    link = models.OneToOneField(OrderAccession, on_delete=models.PROTECT, related_name="removal")
    reason = models.TextField(max_length=REASON_MAX, help_text=NARRATIVE_HELP)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(db_default=Now(), editable=False)

    class Meta:
        default_permissions = ()
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="portal_order_unlinking_reason"
            )
        ]


class ClosingOutcome(models.TextChoices):
    WITHDRAWN = "withdrawn", "Withdrawn by the practice"
    REPLACED = "replaced", "Replaced by another order"


class OrderClosing(models.Model):
    """Why an order will not be accessioned. It is in force until it is reopened (OrderReopening);
    an order has at most one in force, and none while it has a case that is not cancelled. Never
    changed or deleted (migration 0006)."""

    order = models.ForeignKey(PortalOrder, on_delete=models.PROTECT, related_name="closings")
    outcome = models.CharField(max_length=10, choices=ClosingOutcome.choices)
    # The order sent in its place. It may be closed later; this closing keeps naming it.
    replacement = models.ForeignKey(
        PortalOrder, on_delete=models.PROTECT, null=True, related_name="+"
    )
    reason = models.TextField(max_length=REASON_MAX, help_text=NARRATIVE_HELP)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(db_default=Now(), editable=False)

    class Meta:
        default_permissions = ()
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome=ClosingOutcome.WITHDRAWN, replacement__isnull=True)
                | Q(outcome=ClosingOutcome.REPLACED, replacement__isnull=False),
                name="portal_order_closing_outcome",
            ),
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="portal_order_closing_reason"
            ),
        ]

    @classmethod
    def in_force(cls):
        return cls.objects.filter(reopening__isnull=True)


class OrderReopening(models.Model):
    """Why a closed order can be accessioned after all: one for each closing it ends. Never changed
    or deleted (migration 0006)."""

    closing = models.OneToOneField(OrderClosing, on_delete=models.PROTECT, related_name="reopening")
    reason = models.TextField(max_length=REASON_MAX, help_text=NARRATIVE_HELP)
    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reopened_at = models.DateTimeField(db_default=Now(), editable=False)

    class Meta:
        default_permissions = ()
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="portal_order_reopening_reason"
            )
        ]
