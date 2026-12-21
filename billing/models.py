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
