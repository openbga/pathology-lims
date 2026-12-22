"""When an open case is due: the laboratory's turnaround targets counted in its working days.

The rule. A turnaround target (catalog.models.TurnaroundTarget) gives a number of working days for
the cases of one case type and priority, counted from the laboratory date of receipt or the
collection date. The start day itself does not count: the case is due on the Nth working day
after it. A working day is a day of the week the laboratory works (catalog.models.WorkingCalendar)
that is not one of its holidays. Dates are the laboratory's (cases.days). On the laboratory's day
T an open case is

- overdue when its due date is before T;
- due today when its due date is T (only a working day can be a due date);
- not due yet otherwise.

A case whose case type and priority have no active target, and every case while the working week
is not set, has no due date. A closed case (signed out, cancelled) is never overdue or due today.
Due dates are worked out from the targets and calendar as they stand now, never stored: a changed
target or holiday moves the due date of every open case it covers.

Lists and counts. The due date grows with the start day, so on the day T "overdue" for a target of
N days is a start day before D(N), the Nth working day before T, and "due today" is a start day
from D(N) up to the day before D(N-1) (D(0) is T itself) when T is a working day. due_condition
builds that condition for every active target as one Q on Case, so a list's Due filter and a
dashboard count use the same condition and agree. A page reads the calendar and the targets once
(load), in its own reading.

Signed cases. The monthly Turnaround within target (core.quality) judges a first signing by the
same rule: it is within target on or before the due date, and past it once N or more working days
lie strictly between the start day and the day of signing. measured gives a query both numbers, and
the working days the case took.
"""

import datetime
import hashlib
import json
from dataclasses import dataclass

from django.db.models import (
    Case,
    DateField,
    ExpressionWrapper,
    F,
    Func,
    IntegerField,
    Q,
    Value,
    When,
)
from django.db.models.functions import TruncDate

from .days import laboratory_date, laboratory_zone

OVERDUE, TODAY = "overdue", "today"
STATES = ((OVERDUE, "Overdue"), (TODAY, "Due today"))
# Days searched for working days before giving up: a calendar with one working day a week and a
# holiday on most of them still finds 90 working days well within this.
SEARCH_DAYS = 366 * 20


@dataclass(frozen=True)
class Target:
    case_type_id: int
    priority_id: int
    working_days: int
    starts_from: str  # catalog.models.StartsFrom
    case_type: str
    priority: str

    @property
    def text(self):
        days = f"{self.working_days} working day{'s' if self.working_days != 1 else ''}"
        start = "receipt" if self.starts_from == "received" else "collection"
        return f"{days} from {start}"


class WorkingDaysThrough(Func):
    """How many working days fall from 0001-01-01, a Monday, through a date: its whole weeks and
    the days of its last week, less the holidays so far. Arithmetic alone, with no subquery: the
    planner overestimates one per case and spends longer compiling the count than running it."""

    output_field = IntegerField()

    def __init__(self, day, weekdays, holidays):
        # Tuples, so that the expression can be hashed.
        super().__init__(day, weekdays=tuple(weekdays), holidays=tuple(holidays))

    def as_sql(self, compiler, connection, **context):
        day, params = compiler.compile(self.source_expressions[0])
        weekdays = self.extra["weekdays"]
        so_far = [sum(day <= last for day in weekdays) for last in range(7)]
        # Only a holiday on a working day of the week takes one away. width_bucket counts the
        # sorted dates up to `day`.
        holidays = sorted(d for d in self.extra["holidays"] if d.weekday() in weekdays)
        since = f"({day} - DATE '0001-01-01')"
        return (
            f"({since} / 7 * %s + (%s::integer[])[{since} %% 7 + 1]"
            f" - width_bucket({day}, %s::date[]))",
            (*params, len(weekdays), so_far, *params, *params, holidays),
        )


@dataclass(frozen=True)
class Turnaround:
    """The working calendar and the active targets, as one reading has them."""

    weekdays: frozenset  # date.weekday() numbers; empty while the working week is not set
    holidays: frozenset  # dates
    targets: dict  # (case_type_id, priority_id): Target

    @property
    def configured(self):
        """Whether any case can have a due date: the working week is set and a target is active."""
        return bool(self.weekdays and self.targets)

    def is_working(self, day):
        return day.weekday() in self.weekdays and day not in self.holidays

    def add(self, start, days):
        """The `days`-th working day after `start` (the start day does not count)."""
        day = start
        for _ in range(SEARCH_DAYS):
            day += datetime.timedelta(days=1)
            if self.is_working(day):
                days -= 1
                if days == 0:
                    return day
        raise ValueError("The working calendar has too few working days to count this far.")

    def before(self, day, count):
        """The `count`-th working day before `day` (`day` itself for 0)."""
        for _ in range(SEARCH_DAYS):
            if count == 0:
                return day
            day -= datetime.timedelta(days=1)
            if self.is_working(day):
                count -= 1
        raise ValueError("The working calendar has too few working days to count this far.")

    def target_for(self, case_type_id, priority_id):
        return self.targets.get((case_type_id, priority_id)) if self.weekdays else None

    def due(self, case_type_id, priority_id, received_at, collected_on):
        """(due date, Target) of a case with these details, or (None, None) without a target."""
        target = self.target_for(case_type_id, priority_id)
        if target is None:
            return None, None
        start = laboratory_date(received_at) if target.starts_from == "received" else collected_on
        return self.add(start, target.working_days), target

    @property
    def version(self):
        """A short digest of the working days, holidays and active targets, so that a link can
        tell whether its count was worked out from the ones in force now."""
        facts = [
            sorted(self.weekdays),
            sorted(day.isoformat() for day in self.holidays),
            sorted([*key, row.working_days, row.starts_from] for key, row in self.targets.items()),
        ]
        return hashlib.sha256(json.dumps(facts).encode()).hexdigest()[:16]

    def measured(self, ended, path=""):
        """Aliases for rows that reach their case by the ORM `path`, given the laboratory date
        expression `ended`: "allowed", the target's working days (null without a target), and
        "elapsed", the working days strictly between the start day and `ended` (0 or less when it
        ended by its start day). The case ended within its target when elapsed < allowed, which
        is when `ended` is no later than due. "taken" is the working days after the start day
        through `ended`: the count a reader makes on the calendar, not what decides the target (a
        case due on a Friday and signed that Saturday took no more working days and is past)."""

        def covers(target):
            return Q(
                **{
                    f"{path}case_type_id": target.case_type_id,
                    f"{path}priority_id": target.priority_id,
                }
            )

        def through(day):
            return WorkingDaysThrough(day, sorted(self.weekdays), sorted(self.holidays))

        targets = self.targets.values()
        started = TruncDate(f"{path}received_at", tzinfo=laboratory_zone())
        collected = [covers(target) for target in targets if target.starts_from == "collected"]
        if collected:
            started = Case(
                *(When(condition, then=F(f"{path}collected_on")) for condition in collected),
                default=started,
                output_field=DateField(),
            )
        before = through(started)
        return {
            "allowed": Case(
                *(When(covers(target), then=Value(target.working_days)) for target in targets),
                output_field=IntegerField(),
            ),
            # Through the day before `ended`, less those through the start day.
            "elapsed": through(ExpressionWrapper(ended - Value(1), DateField())) - before,
            "taken": through(ended) - before,
        }

    def window(self, working_days, today):
        """For a target of `working_days` on the laboratory's day `today`: (overdue_before,
        today_from, today_before). A start day before `overdue_before` is overdue; one from
        `today_from` up to the day before `today_before` is due today (both None when `today` is
        not a working day, which is never a due date)."""
        last = self.before(today, working_days)  # D(N)
        if not self.is_working(today):
            return last, None, None
        return last, last, self.before(today, working_days - 1)  # D(N), D(N-1)

    def condition(self, state, today):
        """A Q on Case: the cases whose due date makes them `state` (OVERDUE or TODAY) on the
        laboratory's day `today`, whatever their stage (the caller keeps to open cases)."""
        condition = Q(pk__in=[])
        if not self.weekdays:
            return condition
        for target in self.targets.values():
            overdue_before, today_from, today_before = self.window(target.working_days, today)
            if state == OVERDUE:
                start = _start_before(target.starts_from, overdue_before)
            elif today_from is not None:
                start = ~_start_before(target.starts_from, today_from) & _start_before(
                    target.starts_from, today_before
                )
            else:
                continue
            condition |= Q(case_type_id=target.case_type_id, priority_id=target.priority_id) & start
        return condition


def _start_before(starts_from, day):
    """A Q on Case: its start day is before `day`."""
    if starts_from == "received":
        midnight = datetime.datetime.combine(day, datetime.time(), tzinfo=laboratory_zone())
        return Q(received_at__lt=midnight)
    return Q(collected_on__lt=day)


NONE = Turnaround(weekdays=frozenset(), holidays=frozenset(), targets={})


def load():
    """The working calendar and the active targets as they stand now: two queries."""
    from catalog.models import TurnaroundTarget, WorkingCalendar

    calendar = WorkingCalendar.objects.filter(pk=1).first()
    if calendar is None:
        return NONE
    targets = {
        (row.case_type_id, row.priority_id): Target(
            case_type_id=row.case_type_id,
            priority_id=row.priority_id,
            working_days=row.working_days,
            starts_from=row.starts_from,
            case_type=row.case_type.name,
            priority=row.priority.name,
        )
        for row in TurnaroundTarget.objects.filter(is_active=True).select_related(
            "case_type", "priority"
        )
    }
    holidays = frozenset(datetime.date.fromisoformat(item["date"]) for item in calendar.holidays)
    return Turnaround(weekdays=calendar.weekdays(), holidays=holidays, targets=targets)


def due_condition(state, now=None, turnaround=None):
    """The Q of `state` (OVERDUE or TODAY) for the laboratory's day of `now`."""
    from django.utils import timezone

    turnaround = turnaround if turnaround is not None else load()
    return turnaround.condition(state, laboratory_date(now or timezone.now()))


def narrow(queryset, state, now=None, turnaround=None):
    """A list's Due filter: the open cases of `queryset` that are `state` now."""
    from .status import closed

    return queryset.exclude(closed()).filter(due_condition(state, now, turnaround))


@dataclass(frozen=True)
class Due:
    """A case's due date as a page shows it."""

    on: datetime.date
    state: str  # OVERDUE, TODAY or "" (not due yet)
    label: str  # "Overdue 2 d", "Due today", "Due in 3 d"
    tone: str  # danger, warning or neutral
    target: Target


def due_of(turnaround, today, case_type_id, priority_id, received_at, collected_on):
    """The Due of an open case with these details on the laboratory's day `today`, or None."""
    on, target = turnaround.due(case_type_id, priority_id, received_at, collected_on)
    if on is None:
        return None
    if on < today:
        return Due(on, OVERDUE, f"Overdue {(today - on).days} d", "danger", target)
    if on == today:
        return Due(on, TODAY, "Due today", "warning", target)
    return Due(on, "", f"Due in {(on - today).days} d", "neutral", target)


def with_due(rows, *, open_only=True, now=None, turnaround=None):
    """List rows (dicts with due_type_id, due_priority_id, received, due_collected_on and status,
    as cases.selectors and signout.selectors ROW_COLUMNS read them) with their
    "due" (a Due, or None for a closed case or one without a target). Reads the calendar once."""
    from django.utils import timezone

    from .status import is_closed

    turnaround = turnaround if turnaround is not None else load()
    today = laboratory_date(now or timezone.now())
    shown = []
    for row in rows:
        due = None
        if turnaround.configured and not (open_only and is_closed(row.get("status"))):
            due = due_of(
                turnaround,
                today,
                row["due_type_id"],
                row["due_priority_id"],
                row["received"],
                row["due_collected_on"],
            )
        shown.append({**row, "due": due})
    return shown


def for_reading(reading):
    """The calendar and targets of a dashboard's reading (core.dashboards.Reading), read once."""
    if "turnaround" not in reading.memo:
        reading.memo["turnaround"] = load()
    return reading.memo["turnaround"]


def figure_due(reading, state):
    """core.dashboards.Figure.due: the Q on cases that are `state` on the reading's day, as a
    list's Due filter applies it (narrow, whose rows the figure already keeps to open cases), or
    None while no case can have a due date."""
    turnaround = for_reading(reading)
    if not turnaround.configured:
        return None
    return turnaround.condition(state, laboratory_date(reading.now))
