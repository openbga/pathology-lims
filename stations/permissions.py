"""A laboratory reader may find a record. The corresponding bench role verifies it."""

from django.core.exceptions import PermissionDenied

from accounts.roles import ROLES, has_role
from histology.permissions import can_check, can_cut, can_gross

from .models import Station


def can_scan(user, station):
    if station == Station.LOOKUP:
        return has_role(user, *ROLES)
    if station == Station.GROSSING:
        return can_gross(user)
    if station == Station.STAINING:
        return can_check(user)
    return station in (
        Station.PROCESSING,
        Station.EMBEDDING,
        Station.MICROTOMY,
        Station.ASSEMBLY,
    ) and can_cut(user)


def require_scanner(user, station):
    if not can_scan(user, station):
        raise PermissionDenied
