"""Run pages and embedding actions belong to the staff who work with cassettes."""

from stations.models import Station
from stations.permissions import can_scan, require_scanner


def can_process(user):
    return can_scan(user, Station.PROCESSING)


def require_processor(user):
    require_scanner(user, Station.PROCESSING)
