"""Workload records for the person who screened and staff explicitly authorized to supervise."""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Count, DateField, Exists, F, Func, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from accounts.roles import (
    RESCREEN_CYTOLOGY_CAPABILITY,
    ROLES,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    direct_grants,
    roles_and_capabilities,
)
from cases.days import day_start, laboratory_date
from cases.selectors import case_references
from core.concurrency import one_reading
from core.due import due_state
from core.lab_profile import can_manage
from custody.material import valid_id

from .models import WorkloadDay, WorkloadLimit, WorkloadPolicy
from .permissions import SCREEN_ROLES, can_record_workload, require_workload_recorder

LOOKBACK_DAYS = 14
REASSESS_SOON_DAYS = 14
WINDOW = timedelta(hours=24)
_NAME_FIELDS = ("first_name", "last_name", "username")
_ENTRY_FIELDS = ("sequence", "recorded_at", "reason", "zone")
_POLICY_FIELDS = ("maximum", "review_months")
_ASSESSMENT_FIELDS = ("limit", "assessed_on")
_DECLARATION_FIELDS = ("day", "hours", "note")


@dataclass(frozen=True)
class Policy:
    sequence: int
    maximum: int
    review_months: int
    zone: str


@dataclass(frozen=True)
class HistoryEntry:
    sequence: int
    recorded_at: datetime
    reason: str
    zone: str
    recorded_by: str


@dataclass(frozen=True)
class PolicyEntry(HistoryEntry):
    maximum: int
    review_months: int


@dataclass(frozen=True)
class AssessmentEntry(HistoryEntry):
    limit: int
    assessed_on: date


@dataclass(frozen=True)
class DeclarationEntry(HistoryEntry):
    day: date
    hours: Decimal | None
    note: str


@dataclass(frozen=True)
class SlideEvent:
    route: str
    screening_id: int
    recorded_at: datetime
    case_id: int | None
    case_number: str | None
    slide_count: int
    is_demonstration: bool


@dataclass(frozen=True)
class WorkloadState:
    slide_count: int
    maximum: int | None
    review_months: int | None
    zone: str | None
    personal_limit: int | None
    assessed_on: date | None
    hours: Decimal | None
    allowance: int | None

    @property
    def zone_matches(self):
        return self.zone is None or self.zone == settings.TIME_ZONE

    @property
    def remaining(self):
        return None if self.allowance is None else max(0, self.allowance - self.slide_count)

    @property
    def excess(self):
        return None if self.allowance is None else max(0, self.slide_count - self.allowance)


@dataclass(frozen=True)
class WorkloadDayReading:
    user_id: int
    user_name: str
    day: date
    start: datetime
    end: datetime
    day_hours: Decimal
    is_today: bool
    events: tuple[SlideEvent, ...]
    rolling_events: tuple[SlideEvent, ...]
    at: datetime
    state: WorkloadState
    current: WorkloadState
    declarations: tuple[DeclarationEntry, ...]
    assessments: tuple[AssessmentEntry, ...]
    policies: tuple[PolicyEntry, ...]


@dataclass(frozen=True)
class MissingDay:
    day: date
    slide_count: int
    demonstration: bool


@dataclass(frozen=True)
class LimitRow:
    user_id: int
    user_name: str
    limit: int | None
    assessed_on: date | None
    due_on: date | None
    due_state: str
    due_label: str


@dataclass(frozen=True)
class LimitReading:
    policy: Policy | None
    rows: tuple[LimitRow, ...]
    due_count: int
    unassessed_count: int


@dataclass(frozen=True)
class AssessmentReading:
    user_id: int
    user_name: str
    policy: Policy | None
    assessments: tuple[AssessmentEntry, ...]


def can_supervise(reader):
    roles, capabilities = roles_and_capabilities(reader)
    return bool(roles.intersection(ROLES)) and SUPERVISE_CYTOLOGY_CAPABILITY in capabilities


def _require_supervision(reader):
    if not can_supervise(reader):
        raise PermissionDenied("Workload supervision needs the Can supervise cytology capability.")


def _name(user):
    return user.get_full_name() or user.username


@sensitive_variables()
def _history(rows, entry, fields):
    authors = tuple(f"recorded_by__{field}" for field in _NAME_FIELDS)
    history = (
        rows.select_related("recorded_by")
        .only(*_ENTRY_FIELDS, *fields, *authors)
        .order_by("-sequence")
    )
    return tuple(
        entry(
            *(getattr(row, field) for field in _ENTRY_FIELDS),
            _name(row.recorded_by),
            *(getattr(row, field) for field in fields),
        )
        for row in history
    )


def _policy_summary():
    fields = ("sequence", *_POLICY_FIELDS, "zone")
    row = WorkloadPolicy.objects.order_by("-sequence").values_list(*fields).first()
    return Policy(*row) if row else None


def _limit_history(user_id):
    return WorkloadLimit.objects.filter(user_id=user_id)


def _declaration_history(user_id, day):
    return WorkloadDay.objects.filter(user_id=user_id, day=day)


def _active_screeners():
    memberships = User.groups.through.objects.filter(
        user_id=OuterRef("pk"), group__name__in=("admin", *SCREEN_ROLES)
    )
    staff = User.groups.through.objects.filter(user_id=OuterRef("pk"), group__name__in=ROLES)
    direct = direct_grants(
        user_id=OuterRef("pk"),
        permission__content_type__app_label="accounts",
        permission__codename=RESCREEN_CYTOLOGY_CAPABILITY,
    )
    group = User.groups.through.objects.filter(
        user_id=OuterRef("pk"),
        group__permissions__content_type__app_label="accounts",
        group__permissions__codename=RESCREEN_CYTOLOGY_CAPABILITY,
    )
    return User.objects.filter(
        Exists(memberships) | (Exists(staff) & (Exists(direct) | Exists(group))),
        is_active=True,
        client_id__isnull=True,
    )


def _historical_screener(user_id, now):
    if _limit_history(user_id).filter(recorded_at__lte=now).exists():
        return True
    if WorkloadDay.objects.filter(user_id=user_id, recorded_at__lte=now).exists():
        return True
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT FROM cytology_workload_slides WHERE user_id = %s AND recorded_at <= %s
            )
            """,
            [user_id, now],
        )
        return cursor.fetchone()[0]


def _day_subject(reader, user_id, now):
    if user_id == reader.pk and can_record_workload(reader):
        return reader
    _require_supervision(reader)
    if not valid_id(user_id):
        raise Http404("Workload record unavailable.")
    person = get_object_or_404(
        User.objects.filter(client_id__isnull=True).only("is_active", "client", *_NAME_FIELDS),
        pk=user_id,
    )
    if not can_record_workload(person) and not _historical_screener(user_id, now):
        raise Http404("Workload record unavailable.")
    return person


def _day_bounds(day, today):
    if type(day) is not date or day > today:
        raise Http404("Workload date unavailable.")
    try:
        start = day_start(day)
        end = day_start(day + timedelta(days=1))
    except OverflowError as error:
        raise Http404("Workload date unavailable.") from error
    if start >= end:
        raise Http404("Workload date unavailable.")
    return start, end


def _case_source(reader):
    # An out-of-scope case must still count toward the screener's allowance. Its reference
    # stays hidden. The selector's scope includes work on cases since cancelled or moved.
    refs = case_references(reader)
    sql, params = refs.query.sql_with_params()
    return (
        f"""
        FROM cytology_workload_slides AS slides
        LEFT JOIN ({sql}) AS refs (id, number, demonstration) ON refs.id = slides.case_id
        """,
        params,
    )


def _events(reader, user_id, start, through):
    source, params = _case_source(reader)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT slides.route, slides.screening_id, slides.recorded_at, refs.id, refs.number,
                   count(*), coalesce(refs.demonstration, false)
            {source}
            WHERE slides.user_id = %s AND slides.recorded_at >= %s AND slides.recorded_at <= %s
            GROUP BY slides.route, slides.screening_id, slides.recorded_at, refs.id, refs.number,
                     refs.demonstration
            ORDER BY slides.recorded_at DESC, slides.route, slides.screening_id DESC
            """,
            [*params, user_id, start, through],
        )
        return tuple(SlideEvent(*row) for row in cursor.fetchall())


def _state(user_id, at):
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM cytology_workload_state(%s, %s)", [user_id, at])
        return WorkloadState(*cursor.fetchone())


@sensitive_variables()
def _recomputed_state(recorded, policies, assessments, declarations):
    hours = declarations[0].hours if declarations else None
    if not policies:
        return replace(recorded, hours=hours)
    policy = policies[0]
    limit = assessments[0] if assessments else None
    allowance = None
    if policy.zone == settings.TIME_ZONE and limit is not None and hours is not None:
        quota = Decimal(min(policy.maximum, limit.limit)) * min(hours, 8) / 8
        allowance = int(quota.to_integral_value(rounding=ROUND_FLOOR))
    return WorkloadState(
        recorded.slide_count,
        policy.maximum,
        policy.review_months,
        policy.zone,
        limit.limit if limit else None,
        limit.assessed_on if limit else None,
        hours,
        allowance,
    )


@one_reading()
@sensitive_variables()
def day_for(reader, user_id, day, now):
    """One day's work and the rolling window as it stood at day's end or at now.

    Histories show later recorded changes. A recomputation uses the latest policy,
    personal limit and daily declaration known when this page was read.
    """
    person = _day_subject(reader, user_id, now)
    now = now.astimezone(UTC)
    today = laboratory_date(now)
    start, end = _day_bounds(day, today)
    at = min(now, end - timedelta.resolution)
    earliest = datetime.min.replace(tzinfo=UTC)
    rolling_from = at - WINDOW if at - earliest >= WINDOW else None
    events = _events(reader, person.pk, min(start, rolling_from or earliest), at)
    state = _state(person.pk, at)
    days = _declaration_history(person.pk, day).filter(recorded_at__lte=now)
    limits = _limit_history(person.pk).filter(recorded_at__lte=now)
    declarations = _history(days, DeclarationEntry, _DECLARATION_FIELDS)
    assessments = _history(limits, AssessmentEntry, _ASSESSMENT_FIELDS)
    policies = _history(
        WorkloadPolicy.objects.filter(recorded_at__lte=now), PolicyEntry, _POLICY_FIELDS
    )
    if state.maximum is None or not state.zone_matches:
        # SQL picks the declaration date in the policy zone. Use the selected
        # laboratory date when that zone is missing or differs from the deployment.
        known = next((entry for entry in declarations if entry.recorded_at <= at), None)
        state = replace(state, hours=known.hours if known else None, allowance=None)
    is_today = day == today
    day_seconds = Decimal((end - start) // timedelta.resolution) / 1_000_000
    return WorkloadDayReading(
        user_id=person.pk,
        user_name=_name(person),
        day=day,
        start=start,
        end=end,
        day_hours=day_seconds / 3600,
        is_today=is_today,
        events=tuple(event for event in events if event.recorded_at >= start),
        rolling_events=tuple(
            event for event in events if rolling_from is None or event.recorded_at > rolling_from
        ),
        at=at,
        state=state,
        current=state
        if is_today
        else _recomputed_state(state, policies, assessments, declarations),
        declarations=declarations,
        assessments=assessments,
        policies=policies,
    )


@one_reading()
def rolling_summary(reader, now):
    """State used by the screening write guard and the number of demonstration slides."""
    require_workload_recorder(reader)
    source, params = _case_source(reader)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT state.*, demo.total
            FROM cytology_workload_state(%s, %s) AS state
            CROSS JOIN (
                SELECT count(*) AS total
                {source}
                WHERE slides.user_id = %s AND refs.demonstration
                  AND slides.recorded_at > %s - interval '24 hours' AND slides.recorded_at <= %s
            ) AS demo
            """,
            [reader.pk, now, *params, reader.pk, now, now],
        )
        *state, demonstration = cursor.fetchone()
    return WorkloadState(*state), demonstration


def _missing_days(reader, now, *, aggregate):
    require_workload_recorder(reader)
    today = laboratory_date(now)
    start = date.fromordinal(max(date.min.toordinal(), today.toordinal() - LOOKBACK_DAYS + 1))
    try:
        start_at = day_start(start)
    except OverflowError:
        start_at = datetime.min.replace(tzinfo=UTC)
    source, params = _case_source(reader)
    projection = (
        "SELECT count(*), count(*) FILTER (WHERE demonstration) FROM missing"
        if aggregate
        else "SELECT day, slide_count, demonstration FROM missing ORDER BY day DESC"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH work AS (
                SELECT reports_local_time(slides.recorded_at, %s)::date AS day,
                       count(*) AS slide_count,
                       coalesce(bool_or(refs.demonstration), false) AS demonstration
                {source}
                WHERE slides.user_id = %s AND slides.recorded_at >= %s
                  AND slides.recorded_at <= %s
                GROUP BY 1
            ), missing AS (
                SELECT * FROM work
                WHERE (
                    SELECT declaration.hours FROM cytology_workloadday AS declaration
                    WHERE declaration.user_id = %s AND declaration.day = work.day
                      AND declaration.recorded_at <= %s
                    ORDER BY declaration.sequence DESC LIMIT 1
                ) IS NULL
            )
            {projection}
            """,
            [settings.TIME_ZONE, *params, reader.pk, start_at, now, reader.pk, now],
        )
        if aggregate:
            return cursor.fetchone()
        return tuple(MissingDay(*row) for row in cursor.fetchall())


@one_reading()
def missing_days(reader, now):
    return _missing_days(reader, now, aggregate=False)


@one_reading()
def missing_summary(reader, now):
    return _missing_days(reader, now, aggregate=True)


def _assessment_rows(policy):
    head = WorkloadLimit.objects.filter(user_id=OuterRef("pk")).order_by("-sequence")
    rows = _active_screeners().annotate(
        assessed_on=Subquery(head.values("assessed_on")[:1]),
        assessed_limit=Subquery(head.values("limit")[:1]),
    )
    # PostgreSQL adds calendar months in date order and clamps to the target month's last day.
    due_on = Cast(Value(None), DateField())
    if policy:
        months = Func(
            Value(policy.review_months),
            function="make_interval",
            template="%(function)s(months => %(expressions)s)",
        )
        due_on = Func(
            F("assessed_on"),
            months,
            arg_joiner=" + ",
            template="(%(expressions)s)::date",
            output_field=DateField(),
        )
    return rows.annotate(due_on=due_on)


def _soon_days(today):
    return min(REASSESS_SOON_DAYS, (date.max - today).days)


def _due_filter(today):
    return Q(due_on__lte=today + timedelta(days=_soon_days(today)))


def _unassessed_filter():
    return Q(assessed_on__isnull=True)


def _limit_counts(rows, today):
    return rows.aggregate(
        due=Count("pk", filter=_due_filter(today)),
        unassessed=Count("pk", filter=_unassessed_filter()),
    )


@one_reading()
def limit_summary(reader, today):
    if not can_supervise(reader):
        return None, None
    policy = _policy_summary()
    return policy, _limit_counts(_assessment_rows(policy), today) if policy else None


@one_reading()
def limits_for(reader, today, due=False, *, unassessed=False):
    _require_supervision(reader)
    policy = _policy_summary()
    rows = _assessment_rows(policy)
    counts = _limit_counts(rows, today)
    if due:
        rows = rows.filter(_due_filter(today)) if policy else rows.none()
    if unassessed:
        rows = rows.filter(_unassessed_filter())
    presented = []
    for person in rows.only(*_NAME_FIELDS).order_by(*_NAME_FIELDS, "pk"):
        state, label = due_state(person.due_on, today=today, soon_days=_soon_days(today))
        presented.append(
            LimitRow(
                person.pk,
                _name(person),
                person.assessed_limit,
                person.assessed_on,
                person.due_on,
                state,
                label,
            )
        )
    return LimitReading(policy, tuple(presented), counts["due"], counts["unassessed"])


@one_reading()
@sensitive_variables()
def assessment_for(reader, user_id):
    _require_supervision(reader)
    if not valid_id(user_id):
        raise Http404("Workload record unavailable.")
    person = get_object_or_404(_active_screeners().only(*_NAME_FIELDS), pk=user_id)
    assessments = _history(_limit_history(person.pk), AssessmentEntry, _ASSESSMENT_FIELDS)
    return AssessmentReading(person.pk, _name(person), _policy_summary(), assessments)


@one_reading()
@sensitive_variables()
def policy_for(reader):
    if not can_manage(reader):
        raise PermissionDenied("Workload policy setup needs the administrator role.")
    return _history(WorkloadPolicy.objects.all(), PolicyEntry, _POLICY_FIELDS)
