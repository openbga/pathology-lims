"""Portal orders that wait for a case, and which of them are late.

An order waits while it has no case that is not cancelled and is not closed. It is late once more
calendar days than the laboratory's limit (core.lab_profile.save_portal_order_limit) have passed
since its collection date, in the laboratory's time zone. Both are worked out when read, so an order
waits again, from the same collection date, when its case is cancelled, its link is removed or it is
reopened. The staff list, the order's page and the dashboard figure all read them here. Nothing here
reads the patient.
"""

from functools import partial

from django.db.models import Exists, OuterRef

from cases.days import delay_cutoff, laboratory_date

from .accession import live
from .closing import with_state
from .forms import StaffOrderFilter
from .models import MARKED, OrderClosing, PortalOrder
from .permissions import require_reader

PAST_LIMIT = {"limit": "over"}


def without_patient():
    """Every order with its case or closing, read without the patient's details."""
    return with_state(PortalOrder.objects.defer(*MARKED))


def staff_orders(reader):
    """The orders staff who receive specimens may read: all of them, without the patient."""
    require_reader(reader)
    return without_patient()


def waiting(orders):
    """Those of `orders` that wait for a case."""
    return orders.filter(
        ~Exists(live().filter(order_id=OuterRef("pk"))),
        ~Exists(OrderClosing.in_force().filter(order_id=OuterRef("pk"))),
    )


def collection_cutoff(now, lab):
    """Only orders collected on a date before this one are late; None while no limit is set."""
    days = getattr(lab, "portal_order_limit_days", None)
    return delay_cutoff(laboratory_date(now), days) if days is not None else None


def order_filters(cutoff):
    """The filters of the staff list, which the dashboard figure applies too."""

    def refine(orders, cleaned):
        match cleaned.get("case"):
            case "none":
                orders = waiting(orders)
            case "some":
                orders = orders.filter(case_pk__isnull=False)
            case "closed":
                orders = orders.filter(closing_pk__isnull=False)
        if cleaned.get("limit"):
            orders = waiting(orders).filter(collected_on__lt=cutoff)
        return orders

    return {
        "form_class": partial(StaffOrderFilter, cutoff=cutoff),
        "search_fields": ("number", "client_name", "site_name"),
        "filter_fields": {"client": "client"},
        "date_fields": (("submitted", "submitted_at"),),
        "refine": refine,
    }


def with_wait(orders, now, cutoff):
    """`orders` (read by staff_orders) as a list, each with the days it has waited since its
    collection date (days_waiting, None when it does not wait) and whether that is late."""
    orders, today = list(orders), laboratory_date(now)
    for order in orders:
        waits = order.case_pk is None and order.closing_pk is None
        order.days_waiting = (today - order.collected_on).days if waits else None
        order.is_late = waits and cutoff is not None and order.collected_on < cutoff
    return orders
