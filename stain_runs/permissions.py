"""Run operations use the Staining station's bench roles."""

from stations.models import Station
from stations.permissions import can_scan, require_scanner


def can_stain(user):
    return can_scan(user, Station.STAINING)


def require_stainer(user):
    require_scanner(user, Station.STAINING)
