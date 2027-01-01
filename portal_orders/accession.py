"""Accessioning a case from a portal order, and what links the two.

cases.services.accession_receipt calls `hold` and `record` in its own transaction. `hold` locks the
order, so two people who accession the same order at once give one case: the second waits, then is
refused with the case's number. The case takes nothing from the order by itself. A person chooses
the patient, compares the containers and saves what was received (cases.views.accession_page).

A closed order is refused until it is reopened (portal_orders.closing, which takes the same lock).
An order counts as accessioned while it has a case that is not cancelled (`live`): one accessioned
from it, or one accessioned without it and linked afterwards (portal_orders.linking). Its
requisition is then on file for the case: staff who may open the case and see patient information
download it as they do an attached scan. A link that was removed counts nowhere.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, OuterRef, Subquery

from cases.models import case_label
from cases.selectors import case_records
from core.audit import record_event
from core.patient_information import may_view
from core.signoffs import name_of

from .models import OrderAccession, OrderClosing, PortalOrder

NEEDS_VIEW = "Accessioning from a portal order needs Can view patient information."
NOT_THIS_CLIENT = "Choose a portal order of this organization."
SURGICAL_ONLY = "Choose a surgical pathology case type for this portal order."
TAKEN = "{order} already has case {case}. Nothing was saved."
IS_CLOSED = "{person} closed {order}: {outcome}. Nothing was saved."


def live():
    """The links whose case is not cancelled: at most one for each order."""
    return OrderAccession.kept().filter(case__cancelled_at__isnull=True)


def with_case(orders):
    """`orders` with the case of each: case_pk, case_number and case_demonstration,
    None while there is none."""
    found = live().filter(order_id=OuterRef("pk"))
    return orders.annotate(
        case_pk=Subquery(found.values("case_id")[:1]),
        case_number=Subquery(found.values("case__number")[:1]),
        case_demonstration=Subquery(found.values("case__is_demonstration")[:1]),
    )


def on_file():
    """On Case (OuterRef("pk")): the link to the case's order, whose requisition counts as on
    file."""
    return OrderAccession.kept().filter(case_id=OuterRef("pk"))


def order_of(case_id):
    """The number and demonstration mark of the order of case `case_id`, or None."""
    return (
        OrderAccession.kept()
        .filter(case_id=case_id)
        .values(number=F("order__number"), is_demonstration=F("order__is_demonstration"))
        .first()
    )


def linked_case(user, number):
    """(id, patient id) of the newest case of order `number` that this staff account may open, or
    None. A cancelled case keeps its requisition, as it keeps its files."""
    return (
        OrderAccession.kept()
        .filter(order__number=number, case__in=case_records(user))
        .order_by("-pk")
        .values_list("case_id", "case__patient_id")
        .first()
    )


def refuse_closed(order):
    """Inside a change that holds `order`: refused while it is closed. Returns its latest closing,
    since reopened, or None."""
    latest = (
        OrderClosing.objects.filter(order=order)
        .select_related("closed_by", "reopening")
        .order_by("-pk")
        .first()
    )
    if latest is not None and not hasattr(latest, "reopening"):
        raise ValidationError(
            IS_CLOSED.format(
                person=name_of(latest.closed_by),
                order=order.number,
                outcome=latest.get_outcome_display(),
            ),
            code="closed",
        )
    return latest


def refuse_taken(order, message=TAKEN):
    """Inside a change that holds `order`: refused while it has a case, named in `message`."""
    taken = live().filter(order=order).values_list("case__number", "case__is_demonstration").first()
    if taken is not None:
        raise ValidationError(
            message.format(order=order.number, case=case_label(*taken)), code="accessioned"
        )


def hold(actor, order_id, client_id):
    """Inside the accession's transaction, with `actor` held: the order, locked until it commits.
    Refused without the capability, for another organization's order, once it has a case, and while
    it is closed."""
    if not may_view(actor):
        raise PermissionDenied(NEEDS_VIEW)
    if type(order_id) is not int:
        raise ValidationError(NOT_THIS_CLIENT)
    order = (
        PortalOrder.objects.select_for_update()
        .only("pk", "number")
        .filter(pk=order_id, client_id=client_id)
        .first()
    )
    if order is None:
        raise ValidationError(NOT_THIS_CLIENT)
    # Fresh statements after the lock see a closing or a case another person just committed.
    refuse_closed(order)
    refuse_taken(order)
    return order


def record(actor, case, order):
    """Link the new case to its held order. Audited by ids and numbers, never the patient's
    details."""
    link = OrderAccession.objects.create(order=order, case=case, accessioned_by=actor)
    record_event(
        actor=actor,
        action="portal_order.accessioned",
        obj=order,
        after={"number": order.number, "case": case.pk, "case_number": case.number},
    )
    return link
