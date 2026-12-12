"""Every staff role reads case custody. Bench roles record handling of individual items."""

from django.core.exceptions import PermissionDenied

from cases.permissions import can_accession
from catalog.permissions import can_keep_catalog, require_catalog_keeper
from histology.permissions import can_cut, can_gross
from stations.models import Kind


def can_manage_locations(user):
    return can_keep_catalog(user)


def require_manager(user):
    require_catalog_keeper(user)


def can_handover(user, kind):
    return kind in (Kind.PART, Kind.BLOCK, Kind.SLIDE) and (
        can_gross(user) or can_cut(user) or (kind == Kind.PART and can_accession(user))
    )


def require_handover(user, kind):
    if not can_handover(user, kind):
        raise PermissionDenied
