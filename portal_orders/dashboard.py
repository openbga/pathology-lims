"""The portal orders' figure on the Accessioning and client services dashboard (core.dashboards):
orders that have waited longer for a case than the laboratory's limit. It counts the rows of the
staff list with the filter it opens (portal_orders.waiting), so the two cannot disagree."""

from cases.days import DayStart
from core.dashboards import AT_RISK, Figure, register
from core.lab_profile_views import portal_order_limit_text
from core.lists import filtered_rows

from .waiting import PAST_LIMIT, collection_cutoff, order_filters, staff_orders


def _cutoff(reading):
    return collection_cutoff(reading.now, reading.lab)


def _late(reading):
    return filtered_rows(
        staff_orders(reading.reader), PAST_LIMIT, **order_filters(_cutoff(reading))
    )


def register_figures():
    register(
        Figure(
            key="portal_orders_past_limit",
            label="Portal orders past the laboratory's limit",
            roles=("client_services",),
            section=AT_RISK,
            area="cases",
            icon="inbox",
            unit="order",
            definition="Portal orders without a case, and not closed, more than the laboratory's "
            "limit in calendar days after collection. The oldest is by the collection date. Look "
            "for the specimens and ask the practice, then accession, link or close the order.",
            rows=_late,
            url="portal_orders:list",
            params=PAST_LIMIT,
            oldest=lambda: DayStart("collected_on"),
            oldest_word="collected",
            oldest_is_day=True,
            demonstration="is_demonstration",
            shown=lambda reading: _cutoff(reading) is not None,
            absent="An administrator can set Days before a portal order counts as late on "
            "Laboratory profile. Open Portal orders with Case set to Not accessioned for every "
            "order that waits.",
            setting=lambda reading: portal_order_limit_text(reading.lab),
            tone="danger",
        )
    )
