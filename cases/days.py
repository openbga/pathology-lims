"""The laboratory's day, as every page and service of cases works it out.

"Today", the year of a case number and every date filter use the laboratory's time zone
(settings.TIME_ZONE) explicitly, never the zone active on the thread.
"""

import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import DateTimeField, Func, Value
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


def day_start(day):
    """First instant of this laboratory date, or of the next valid date if skipped.

    fold=0 chooses the earlier of two midnights. In a gap the two offsets instead
    bracket the transition. Find the first valid instant even if the gap began
    before midnight, rather than advancing midnight by the full gap.
    """
    zone = laboratory_zone()
    midnight = datetime.datetime.combine(day, datetime.time(), tzinfo=zone)
    start = midnight.astimezone(datetime.UTC)
    if start.astimezone(zone) == midnight:
        return start
    before = midnight.replace(fold=1).astimezone(datetime.UTC)
    while start - before > datetime.timedelta.resolution:
        middle = before + (start - before) // 2
        if laboratory_date(middle) < day:
            before = middle
        else:
            start = middle
    return start


class DayStart(Func):
    """The first instant of a date column in the laboratory's time zone, so a date reads as a time
    on the dashboard: "Oldest due 3 days ago" counts laboratory dates (core.dashboards.waited).
    SQL: (date::timestamp AT TIME ZONE zone)."""

    arg_joiner = "::timestamp AT TIME ZONE "
    template = "(%(expressions)s)"
    output_field = DateTimeField()

    def __init__(self, day):
        super().__init__(day, Value(settings.TIME_ZONE))


def delay_cutoff(day, days):
    """Only receipts strictly before this date are delayed on `day`."""
    return day - datetime.timedelta(days=days)
