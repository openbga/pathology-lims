"""Which orders a portal account may submit and read.

The right rests on the account's current portal access (clients.portal.current_access) naming a
clinician it orders for (PortalAccess.ordering_clinician), who is active and linked to the
account's organization. It covers the active sites the access covers where that clinician works,
and an order without a site only when both the access and the clinician's link are for the whole
organization. One rule decides submitting, viewing and printing, worked out again on each request:
an account that may no longer order somewhere no longer reads the orders submitted there.
"""

from dataclasses import dataclass

from django.db.models import Q, QuerySet

from clients.models import ClientSite, Clinician, ClinicianAffiliation
from clients.portal import access_and_sites

from .models import PortalOrder


@dataclass(frozen=True)
class OrderingRight:
    client_id: int
    clinician: Clinician
    sites: QuerySet[ClientSite]
    without_site: bool


def ordering_right(user):
    """The account's right to order as it stands now, or None."""
    access, sites = access_and_sites(user)
    if access is None or access.ordering_clinician_id is None:
        return None
    clinician = access.ordering_clinician
    links = set(
        ClinicianAffiliation.objects.filter(
            clinician_id=clinician.pk,
            clinician__is_active=True,
            client_id=user.client_id,
            client__is_active=True,
            is_active=True,
        ).values_list("site_id", flat=True)
    )
    if not links:
        return None
    everywhere = None in links
    if not everywhere:
        sites = sites.filter(pk__in=links)
    without_site = everywhere and access.whole_organization
    if not without_site and not sites.exists():
        return None
    return OrderingRight(user.client_id, clinician, sites, without_site)


def orders_for(right):
    """The orders an account with this right may read: none without one."""
    if right is None:
        return PortalOrder.objects.none()
    place = Q(site__in=right.sites)
    if right.without_site:
        place |= Q(site__isnull=True)
    return PortalOrder.objects.filter(
        place, client_id=right.client_id, ordering_clinician_id=right.clinician.pk
    )
