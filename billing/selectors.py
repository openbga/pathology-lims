"""Reads of a case's bill-to and coverage details: the case page's panel and the details page's
history. Neither reads a marked value (billing.models.MARKED): the panel says whether details
exist, and billing staff also see the bill-to party and the payers."""

from dataclasses import dataclass

from django.db.models import OuterRef

from cases.selectors import case_records
from core.models import AuditEvent
from core.signoffs import name_of

from .models import BillingDetails
from .permissions import can_bill

DETAILS_TYPE = BillingDetails._meta.label_lower
ACTIONS = {
    "billingdetails.recorded": "Details recorded",
    "billingdetails.changed": "Details changed",
}


@dataclass(frozen=True)
class Panel:
    case_id: int
    recorded: bool
    changed_at: object
    changed_by: str
    # Billing staff only: what the details say, without patient information.
    biller: bool
    bill_to: str
    payer: str
    secondary_payer: str
    can_change: bool


def with_bill_to():
    """On Case (OuterRef("pk")): its details when they name a bill-to party. A case without one
    is on Billing's dashboard and in the case list's Bill-to party: None."""
    return BillingDetails.objects.filter(case_id=OuterRef("pk")).exclude(bill_to="")


def case_panel(user, facts):
    """The Bill-to and coverage panel of the case's page, drawn in its one reading: every staff
    role that opens the case sees whether details exist (case_records checks the reader)."""
    if not case_records(user).filter(pk=facts.pk).exists():
        return None
    details = (
        BillingDetails.objects.filter(case_id=facts.pk)
        .select_related("changed_by")
        .only(
            "bill_to",
            "bill_to_other",
            "payer",
            "secondary_payer",
            "changed_at",
            "changed_by__username",
            "changed_by__first_name",
            "changed_by__last_name",
        )
        .first()
    )
    biller = can_bill(user)
    return Panel(
        case_id=facts.pk,
        recorded=details is not None,
        changed_at=details.changed_at if details else None,
        changed_by=name_of(details.changed_by) if details else "",
        biller=biller,
        bill_to=details.bill_to_label if details and biller else "",
        payer=details.payer if details and biller else "",
        secondary_payer=details.secondary_payer if details and biller else "",
        can_change=biller and facts.cancelled_at is None,
    )


def _label(name):
    label = str(BillingDetails._meta.get_field(name).verbose_name)
    if name.startswith("secondary_"):
        return f"Secondary {label[0].lower()}{label[1:]}"
    return label


def history(details):
    """The details' changes, oldest first: what happened, who, when and the reason. The marked
    values never reached the events (core.audit)."""
    if details is None:
        return ()
    events = (
        AuditEvent.objects.filter(object_type=DETAILS_TYPE, object_id=str(details.pk))
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    return tuple(
        {
            "title": ACTIONS.get(event.action, event.action),
            "at": event.occurred_at,
            "actor": event.actor,
            "reason": event.reason,
            "detail": (
                ("Recorded: " if event.action == "billingdetails.recorded" else "Changed: ")
                + ", ".join(_label(n) for n in changed)
                if changed
                else ""
            ),
        }
        for event in events
        for changed in [(event.after or {}).get("changed") or []]
    )
