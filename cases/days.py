"""The laboratory's day, as every page and service of cases works it out.

"Today", the year of a case number and every date filter use the laboratory's time zone
(settings.TIME_ZONE) explicitly, never the zone active on the thread.
"""

import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone


def laboratory_zone():
    return ZoneInfo(settings.TIME_ZONE)


def laboratory_date(moment):
    """The laboratory's date of an aware instant."""
    return timezone.localtime(moment, laboratory_zone()).date()


def wall_time(naive):
    """Resolve a laboratory clock reading, using the first occurrence of a repeated hour."""
    zone = laboratory_zone()
    first = naive.replace(tzinfo=zone, fold=0)
    if first.astimezone(datetime.UTC).astimezone(zone).replace(tzinfo=None) != naive:
        raise ValueError("This time does not exist in the laboratory's time zone. Check the time.")
    return first
