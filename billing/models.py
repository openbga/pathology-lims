"""Who a case is billed to and the coverage details from its requisition (docs/roadmap.md, "Bill-to
and coverage details on a case").

One row per case, made the first time billing staff record anything and changed in place with a
reason; each save is an audit event (billing.services). Every field is optional. The member
numbers, subscriber details and authorization reference are patient information
(core.patient_information.mark, in billing.apps): kept out of audit payloads, kept typing and
email, and shown only to an account holding Can view patient information.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

TEXT_MAX = 200
NUMBER_MAX = 100


class BillTo(models.TextChoices):
    CLIENT = "client", "Client organization"
    PATIENT = "patient", "Patient"
    PAYER = "payer", "Payer"
    OTHER = "other", "Other"


# The coverage fields, once for the primary coverage and once, prefixed, for the secondary.
COVERAGE = (
    "payer",
    "member_number",
    "group_number",
    "subscriber_name",
    "subscriber_relationship",
    "effective_from",
    "effective_to",
)
SECONDARY = tuple(f"secondary_{name}" for name in COVERAGE)
# The fields that hold patient information (billing.apps marks them).
MARKED = (
    "member_number",
    "subscriber_name",
    "subscriber_relationship",
    "secondary_member_number",
    "secondary_subscriber_name",
    "secondary_subscriber_relationship",
    "authorization_reference",
)
EDITABLE = ("bill_to", "bill_to_other", *COVERAGE, *SECONDARY, "authorization_reference")
DATES = ("effective_from", "effective_to", "secondary_effective_from", "secondary_effective_to")


class BillingDetails(models.Model):
    case = models.OneToOneField(
        "cases.Case", on_delete=models.PROTECT, related_name="billing_details"
    )
    bill_to = models.CharField("Bill to", max_length=10, choices=BillTo.choices, blank=True)
    bill_to_other = models.CharField("Other bill-to party", max_length=NUMBER_MAX, blank=True)
    authorization_reference = models.CharField(
        "Authorization reference", max_length=NUMBER_MAX, blank=True
    )
    revision = models.PositiveIntegerField(default=1)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(default=timezone.now)

    # The primary coverage.
    payer = models.CharField("Payer", max_length=TEXT_MAX, blank=True)
    member_number = models.CharField("Member number", max_length=NUMBER_MAX, blank=True)
    group_number = models.CharField("Group number", max_length=NUMBER_MAX, blank=True)
    subscriber_name = models.CharField("Subscriber", max_length=TEXT_MAX, blank=True)
    subscriber_relationship = models.CharField(
        "Subscriber's relationship to the patient", max_length=NUMBER_MAX, blank=True
    )
    effective_from = models.DateField("Effective from", null=True, blank=True)
    effective_to = models.DateField("Effective to", null=True, blank=True)
    # The secondary coverage, the same fields.
    secondary_payer = models.CharField("Payer", max_length=TEXT_MAX, blank=True)
    secondary_member_number = models.CharField("Member number", max_length=NUMBER_MAX, blank=True)
    secondary_group_number = models.CharField("Group number", max_length=NUMBER_MAX, blank=True)
    secondary_subscriber_name = models.CharField("Subscriber", max_length=TEXT_MAX, blank=True)
    secondary_subscriber_relationship = models.CharField(
        "Subscriber's relationship to the patient", max_length=NUMBER_MAX, blank=True
    )
    secondary_effective_from = models.DateField("Effective from", null=True, blank=True)
    secondary_effective_to = models.DateField("Effective to", null=True, blank=True)

    class Meta:
        default_permissions = ()
        verbose_name = "bill-to and coverage details"
        verbose_name_plural = "bill-to and coverage details"
        constraints = [
            models.CheckConstraint(
                condition=Q(bill_to="") | Q(bill_to__in=BillTo.values),
                name="billingdetails_bill_to",
                violation_error_message="Choose a bill-to party from the list.",
            ),
            models.CheckConstraint(
                condition=Q(bill_to=BillTo.OTHER, bill_to_other__regex=r"\S")
                | (~Q(bill_to=BillTo.OTHER) & Q(bill_to_other="")),
                name="billingdetails_other",
                violation_error_message="Name the other bill-to party only when Other is chosen.",
            ),
            *(
                models.CheckConstraint(
                    condition=Q(**{f"{prefix}effective_from__isnull": True})
                    | Q(**{f"{prefix}effective_to__isnull": True})
                    | Q(**{f"{prefix}effective_to__gte": F(f"{prefix}effective_from")}),
                    name=f"billingdetails_{prefix}dates",
                    violation_error_message="The coverage cannot end before it starts.",
                )
                for prefix in ("", "secondary_")
            ),
            models.CheckConstraint(
                condition=Q(changed_at__gte=F("recorded_at")),
                name="billingdetails_chronology",
            ),
        ]

    def __str__(self):
        return f"Bill-to and coverage details of case {self.case_id}"

    @property
    def bill_to_label(self):
        if self.bill_to == BillTo.OTHER:
            return self.bill_to_other
        return self.get_bill_to_display() if self.bill_to else ""


# --- Charge lines (docs/roadmap.md, "Charge lines and their export") ----------------------------

CODE_MAX = 40
DESCRIPTION_MAX = 200
COMPONENT_MAX = 40
REASON_MAX = 1000
UNITS_MAX = 999


class ChargeEvent(models.TextChoices):
    """What a charge rule charges for: each item of a case it finds (billing.charges)."""

    PART_GROSSED = "part_grossed", "Part grossed"
    BLOCK = "block", "Block"
    SLIDE = "slide", "Slide"
    STAIN = "stain", "Stain"
    PROCEDURE = "procedure", "Procedure"
    SIGNED_OUT = "signed_out", "Case signed out"


class ChargeRule(models.Model):
    """One of the laboratory's rules: for each item of a case that `event` finds, a line with this
    code, description, units and component. No rule ships with the software. A rule keeps its event
    and its stain or procedure; the rest changes with a reason, and a rule is retired, never
    deleted. A line copies what the rule said when it was made, so a later change of the rule
    never changes a line."""

    event = models.CharField("Charged for", max_length=20, choices=ChargeEvent.choices)
    stain = models.ForeignKey(
        "catalog.Stain", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    procedure = models.ForeignKey(
        "catalog.Procedure", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    code = models.CharField("Code", max_length=CODE_MAX)
    description = models.CharField("Description", max_length=DESCRIPTION_MAX)
    units = models.PositiveSmallIntegerField("Units", default=1)
    component = models.CharField("Component", max_length=COMPONENT_MAX, blank=True)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["event", "code", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(event__in=ChargeEvent.values),
                name="chargerule_event",
                violation_error_message="Choose what the rule charges for from the list.",
            ),
            models.CheckConstraint(
                condition=Q(event=ChargeEvent.STAIN, stain__isnull=False, procedure__isnull=True)
                | Q(event=ChargeEvent.PROCEDURE, procedure__isnull=False, stain__isnull=True)
                | (
                    ~Q(event__in=(ChargeEvent.STAIN, ChargeEvent.PROCEDURE))
                    & Q(stain__isnull=True, procedure__isnull=True)
                ),
                name="chargerule_target",
                violation_error_message="Choose a stain for a stain rule and a procedure for a "
                "procedure rule, and neither otherwise.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=r"\S") & Q(description__regex=r"\S"),
                name="chargerule_code_given",
                violation_error_message="Give the code and its description.",
            ),
            models.CheckConstraint(
                condition=Q(units__gte=1, units__lte=UNITS_MAX),
                name="chargerule_units",
                violation_error_message=f"Give units from 1 to {UNITS_MAX}.",
            ),
        ]

    def __str__(self):
        return f"Charge rule {self.code}"

    @property
    def charged_for(self):
        """What the rule charges for, as the pages name it: "Stain: PAS", "Block"."""
        label = self.get_event_display()
        if self.event == ChargeEvent.STAIN and self.stain_id:
            return f"{label}: {self.stain.name}"
        if self.event == ChargeEvent.PROCEDURE and self.procedure_id:
            return f"{label}: {self.procedure.name}"
        return label


class SourceKind(models.TextChoices):
    """The kind of item a line made from a rule charges for."""

    CASE = "case", "Case"
    PART = "part", "Part"
    BLOCK = "block", "Block"
    SLIDE = "slide", "Slide"


class ChargeExport(models.Model):
    """One export of ready lines to the billing system: the period of service dates it covered,
    who ran it and when. The lines it took name it (ChargeLine.export); each download of its file
    is an access record of every case in it."""

    period_from = models.DateField("Service dates from")
    period_to = models.DateField("Service dates to")
    exported_at = models.DateTimeField("Exported", default=timezone.now)
    exported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    line_count = models.PositiveIntegerField("Lines")

    class Meta:
        ordering = ["-exported_at", "-pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(period_to__gte=F("period_from")),
                name="chargeexport_period",
                violation_error_message="The period cannot end before it starts.",
            ),
            models.CheckConstraint(condition=Q(line_count__gte=1), name="chargeexport_lines"),
        ]

    def __str__(self):
        return f"Charge export {self.pk}"

    @property
    def filename(self):
        return f"charge-export-{self.pk}-{self.period_from:%Y%m%d}-{self.period_to:%Y%m%d}.csv"


class ChargeLine(models.Model):
    """One charge of a case: made from a rule for one item (once for each rule and item, so making
    the lines again adds only the missing ones), or added by billing staff with a reason. Billing
    staff review it, or void it with a reason; a reviewed line that is not voided is ready, and an
    export takes it once. Nothing is deleted, and an exported line no longer changes."""

    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="charge_lines")
    rule = models.ForeignKey(
        ChargeRule, on_delete=models.PROTECT, null=True, blank=True, related_name="lines"
    )
    source_kind = models.CharField(max_length=5, choices=SourceKind.choices, blank=True)
    source_id = models.BigIntegerField(null=True, blank=True)
    item = models.CharField("Item", max_length=40, blank=True)
    code = models.CharField("Code", max_length=CODE_MAX)
    description = models.CharField("Description", max_length=DESCRIPTION_MAX)
    units = models.PositiveSmallIntegerField("Units")
    component = models.CharField("Component", max_length=COMPONENT_MAX, blank=True)
    service_date = models.DateField("Service date")
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_reason = models.TextField("Reason for adding", max_length=REASON_MAX, blank=True)
    reviewed_at = models.DateTimeField("Reviewed", null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    voided_at = models.DateTimeField("Voided", null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    void_reason = models.TextField("Reason for voiding", max_length=REASON_MAX, blank=True)
    export = models.ForeignKey(
        ChargeExport, on_delete=models.PROTECT, null=True, blank=True, related_name="lines"
    )

    class Meta:
        ordering = ["case", "service_date", "pk"]
        default_permissions = ()
        indexes = [models.Index(fields=["service_date"], name="chargeline_service_date")]
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "source_kind", "source_id"],
                condition=Q(rule__isnull=False),
                name="chargeline_once_per_rule_and_item",
            ),
            models.CheckConstraint(
                # From a rule for one item, or added with a reason.
                condition=(
                    Q(rule__isnull=False, source_id__isnull=False, added_reason="")
                    & Q(source_kind__in=SourceKind.values)
                )
                | (
                    Q(rule__isnull=True, source_id__isnull=True, source_kind="")
                    & Q(added_reason__regex=r"\S")
                ),
                name="chargeline_origin",
                violation_error_message="A line comes from a rule for one item, or is added "
                "with a reason.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=r"\S") & Q(description__regex=r"\S"),
                name="chargeline_code_given",
                violation_error_message="Give the code and its description.",
            ),
            models.CheckConstraint(
                condition=Q(units__gte=1, units__lte=UNITS_MAX),
                name="chargeline_units",
                violation_error_message=f"Give units from 1 to {UNITS_MAX}.",
            ),
            models.CheckConstraint(
                condition=Q(reviewed_at__isnull=True, reviewed_by__isnull=True)
                | Q(reviewed_at__isnull=False, reviewed_by__isnull=False),
                name="chargeline_reviewed_whole",
            ),
            models.CheckConstraint(
                condition=Q(voided_at__isnull=True, voided_by__isnull=True, void_reason="")
                | (
                    Q(voided_at__isnull=False, voided_by__isnull=False)
                    & Q(void_reason__regex=r"\S")
                ),
                name="chargeline_voided_whole",
                violation_error_message="A line is voided with who, when and why.",
            ),
            models.CheckConstraint(
                # Only a ready line is exported: reviewed and not voided.
                condition=Q(export__isnull=True)
                | Q(reviewed_at__isnull=False, voided_at__isnull=True),
                name="chargeline_exported_ready",
            ),
        ]

    def __str__(self):
        # The code only: whatever prints a line names no patient.
        return f"Charge line {self.code}"

    @property
    def state(self):
        return line_state(self)


class LineState(models.TextChoices):
    TO_REVIEW = "to_review", "To review"
    READY = "ready", "Ready"
    EXPORTED = "exported", "Exported"
    VOIDED = "voided", "Voided"


def line_state(line):
    if line.voided_at is not None:
        return LineState.VOIDED
    if line.export_id is not None:
        return LineState.EXPORTED
    if line.reviewed_at is not None:
        return LineState.READY
    return LineState.TO_REVIEW


# Each state as a condition on ChargeLine, for the list's filter and the dashboard's counts.
STATE_CONDITIONS = {
    LineState.TO_REVIEW: Q(voided_at__isnull=True, reviewed_at__isnull=True),
    LineState.READY: Q(voided_at__isnull=True, reviewed_at__isnull=False, export__isnull=True),
    LineState.EXPORTED: Q(export__isnull=False),
    LineState.VOIDED: Q(voided_at__isnull=False),
}
