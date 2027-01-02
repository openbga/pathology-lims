"""Monthly quality indicators and the records behind them.

One reading supplies the account, seal, limit and clock. Each series uses one
statement for all 13 periods. The linked lists use the same scopes and predicates.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db import connection
from django.db.models import (
    Aggregate,
    BigIntegerField,
    Case,
    CharField,
    Count,
    F,
    FilteredRelation,
    FloatField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, TruncDate, TruncMonth

from accounts.roles import require_role
from cases.days import day_start, delay_cutoff, laboratory_date, laboratory_zone
from cases.selectors import readable_cases
from cases.stages import SPENT, spent
from cases.turnaround import NONE, Turnaround
from cases.turnaround import load as load_turnaround
from histology.models import Slide
from histology.rejections import stained_kinds
from reports.call_models import COMMUNICATIONS, CallEntry, CallKind
from reports.models import ReportVersion, VersionKind
from requisitions.models import Deficiency
from signout.models import ReviewAgreement, SecondReviewReply

from . import demo
from .models import Lab


@dataclass(frozen=True)
class Month:
    first: date
    start: datetime
    end: datetime  # exclusive, either the calculation instant or the next month's start
    day: date  # date on which the open cases are aged
    partial: bool

    @property
    def key(self):
        return self.first.strftime("%Y-%m")

    def during(self, field):
        return between(field, self.start, self.end)


def between(field, start, end):
    return Q(**{f"{field}__gte": start, f"{field}__lt": end})


def months(now):
    """The laboratory's current month to date and 12 completed months, newest first."""
    day = laboratory_date(now)
    end = now.astimezone(UTC)
    periods = []
    for index in range(13):
        first = day.replace(day=1)
        start = day_start(first)
        periods.append(Month(first, start, end, day, index == 0))
        day = laboratory_date(start - datetime.resolution)
        end = start
    return periods


@dataclass(frozen=True)
class Reading:
    cases: QuerySet
    months: list[Month]
    days: int | None
    sealed: bool
    minutes: int | None = None
    turnaround: Turnaround = NONE

    def during(self, field):
        return between(field, self.months[-1].start, self.months[0].end)


def reading(reader, now):
    return scope_of(reader, now, Lab.objects.filter(pk=1).first(), load_turnaround())


def scope_of(reader, now, lab, targets):
    """The scope from a laboratory row and turnaround targets the caller has already read."""
    require_role(reader, "supervisor")
    cases = readable_cases(reader)
    sealed = lab is not None and demo.is_sealed(lab)
    if not sealed:
        cases = cases.filter(is_demonstration=False)
    return Reading(
        cases,
        months(now),
        getattr(lab, "case_delay_days", None),
        sealed,
        getattr(lab, "intraoperative_report_minutes", None),
        targets,
    )


def _rate(count, total, scale):
    """One decimal place, rounding a tie up. None when no rate can be calculated."""
    if not total:
        return None
    return (Decimal(scale * count) / total).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def per_hundred(count, total):
    return _rate(count, total, 100)


def per_thousand(count, total):
    return _rate(count, total, 1000)


def _counts(rows, conditions):
    """One SQL aggregate, two conditional counts per month."""
    totals = rows.aggregate(
        **{
            f"{cohort}_{index}": Count("pk", filter=predicate)
            for index, pair in enumerate(conditions)
            for cohort, predicate in pair.items()
        }
    )
    return [
        {cohort: totals[f"{cohort}_{index}"] for cohort in pair}
        for index, pair in enumerate(conditions)
    ]


# One original per report. Subtract dates in the laboratory zone, never elapsed hours.
def _originals(scope):
    zone = laboratory_zone()
    return ReportVersion.objects.filter(report__case__in=scope.cases, sequence=1).alias(
        signed_day=TruncDate("signed_at", tzinfo=zone),
    )


def _signed(month, days):
    signed = month.during("signed_at")
    received = TruncDate("report__case__received_at", tzinfo=laboratory_zone())
    return {"all": signed, "delayed": signed & Q(signed_day__gt=received + days)}


def signed_counts(scope):
    return _counts(
        _originals(scope).filter(scope.during("signed_at")),
        [_signed(month, scope.days) for month in scope.months],
    )


TURNAROUND_COHORTS = {
    "all": Q(allowed__isnull=False),
    "within": Q(elapsed__lt=F("allowed")),
    "outside": Q(elapsed__gte=F("allowed")),
    "untargeted": Q(allowed__isnull=True),
}


def _turnaround(scope, period):
    """First signings of the period measured against the targets and working days in force now."""
    return (
        _originals(scope)
        .filter(period.during("signed_at"))
        .annotate(**scope.turnaround.measured(F("signed_day"), "report__case__"))
    )


def turnaround_counts(scope):
    rows = {month.first: dict.fromkeys(TURNAROUND_COHORTS, 0) for month in scope.months}
    counted = (
        _turnaround(scope, scope)
        .order_by()
        .values(month=_month("signed_at"))
        .annotate(
            **{key: Count("pk", filter=condition) for key, condition in TURNAROUND_COHORTS.items()}
        )
    )
    for entry in counted:
        rows[entry.pop("month")] = entry
    return list(rows.values())


class Median(Aggregate):
    """The middle value, or the mean of the two middle values."""

    template = "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()  # of whole numbers: exact, whole or a half


# What a month's Turnaround within target is broken down by: the path from a first report to the
# record, and that record's fields a row is named from. A case keeps its type for good. The
# pathologist is the one who signed the first report.
BREAKDOWNS = {
    "case_type": ("report__case__case_type", ("code", "name")),
    "pathologist": ("signed_by", ("first_name", "last_name", "username")),
}


def turnaround_breakdown(scope, month, by=None):
    """The month's first signings in one row for each `by` (a BREAKDOWNS key), or in one row for
    all of them: turnaround_counts' cohorts and the median working days of cases with a target."""
    figures = {
        **{key: Count("pk", filter=condition) for key, condition in TURNAROUND_COHORTS.items()},
        "median_days": Median("taken", filter=TURNAROUND_COHORTS["all"]),
    }
    rows = _turnaround(scope, month).order_by()
    if by is None:
        return [rows.aggregate(**figures)]
    path, fields = BREAKDOWNS[by]
    names = {field: F(f"{path}__{field}") for field in fields}
    return list(rows.values(group=F(f"{path}_id"), **names).annotate(**figures).order_by(*fields))


# Whether a first signing's stages were recorded from accession (cases.stages), so it can be timed.
STAGE_COHORTS = {
    "timed": Q(accessioning__isnull=False),
    "untimed": Q(accessioning__isnull=True),
}


def _staged(scope, month):
    """The month's first signings with the time each case spent in each stage before it."""
    return (
        _originals(scope)
        .filter(month.during("signed_at"))
        .annotate(**spent("report__case__", F("signed_at")))
    )


def stage_breakdown(scope, month):
    """{by: {group: figures}} for each BREAKDOWNS key, with the month's own figures under None: the
    STAGE_COHORTS counts and the median time in each stage (None where no case entered it).

    The inner query is the one the linked lists show. One statement groups it every way at once."""
    groups = {by: F(f"{path}_id") for by, (path, _) in BREAKDOWNS.items()}
    rows = _staged(scope, month).order_by().values("pk", *SPENT, **groups)
    sql, params = rows.query.get_compiler(connection=connection, elide_empty=False).as_sql()
    medians = ", ".join(f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {key})" for key in SPENT)
    names = ", ".join(groups)
    found = {by: {} for by in groups}
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT {names}, COUNT(accessioning), COUNT(*) - COUNT(accessioning), {medians}
            FROM ({sql}) AS staged
            GROUP BY GROUPING SETS ({", ".join(f"({by})" for by in groups)}, ())
            """,
            params,
        )
        for row in cursor:
            keys, figures = row[: len(groups)], row[len(groups) :]
            entry = dict(zip((*STAGE_COHORTS, *SPENT), figures, strict=True))
            # Every first signing has a case type and a signer: a null key is a wider grouping.
            for by, key in zip(groups, keys, strict=True):
                if key is not None or not any(keys):
                    found[by][key] = entry
    return found


def breakdown_fields(by, pk):
    """What names the row of `pk`, or None unless a first report has been signed for it."""
    path, fields = BREAKDOWNS[by]
    return (
        ReportVersion.objects.filter(sequence=1, **{f"{path}_id": pk})
        .order_by()
        .values(**{field: F(f"{path}__{field}") for field in fields})
        .first()
    )


def _backlog(scope):
    # LEFT JOIN on the unique (report, sequence) pair. One original time per case,
    # including null for unsigned cases. A current stage says nothing about past work.
    return scope.cases.alias(
        original=FilteredRelation("report__versions", condition=Q(report__versions__sequence=1))
    )


def _unsigned(cutoff):
    return Q(original__signed_at__isnull=True) | Q(original__signed_at__gte=cutoff)


def _open(month, days):
    eligible = Q(created_at__lt=month.end, received_at__lt=month.end) & _unsigned(month.end)
    late = Q(received_at__lt=day_start(delay_cutoff(month.day, days)))
    return {"all": eligible, "delayed": eligible & late}


def open_counts(scope):
    # Include arrears from before the window, but no case already signed by
    # the first cutoff or entered on or after the last.
    end = scope.months[0].end
    return _counts(
        _backlog(scope).filter(
            _unsigned(scope.months[-1].end), created_at__lt=end, received_at__lt=end
        ),
        [_open(month, scope.days) for month in scope.months],
    )


def _slides(scope):
    return Slide.objects.filter(stained_kinds(), part__case__in=scope.cases)


def _checked(period):
    rejected = period.during("rejected_at")
    return {"all": rejected | period.during("checked_at"), "rejected": rejected}


def slide_counts(scope):
    return _counts(
        _slides(scope).filter(_checked(scope)["all"]),
        [_checked(month) for month in scope.months],
    )


def _issues(cases, period):
    return Deficiency.objects.filter(period.during("raised_at"), case__in=cases)


def _receipts(cases, period):
    return cases.filter(period.during("received_at"))


def _month(field):
    return TruncMonth(TruncDate(field, tzinfo=laboratory_zone()))


def _by_month(rows, field, reason=None):
    """Match the columns of the two grouped cohorts. A null reason marks the denominator."""
    return (
        rows.order_by()
        .values(
            month=_month(field),
            reason_pk=F(f"{reason}_id") if reason else Value(None, output_field=BigIntegerField()),
            code=F(f"{reason}__code") if reason else Value(None, output_field=CharField()),
            name=F(f"{reason}__name") if reason else Value(None, output_field=CharField()),
        )
        .annotate(total=Count("pk"))
    )


def _reason_counts(scope, denominator, numerator, denominator_key):
    rows = {month.first: {denominator_key: 0, "all": 0, "reasons": []} for month in scope.months}
    for entry in denominator.union(numerator, all=True).order_by("month", "code"):
        row = rows[entry["month"]]
        if entry["reason_pk"] is None:
            row[denominator_key] = entry["total"]
        else:
            row["all"] += entry["total"]
            row["reasons"].append(entry)
    return list(rows.values())


def deficiency_counts(scope):
    """Count receipts and issues independently, including issues on older cases."""
    receipts = _by_month(_receipts(scope.cases, scope), "received_at")
    issues = _by_month(_issues(scope.cases, scope), "raised_at", "reason")
    return _reason_counts(scope, receipts, issues, "receipts")


def _amendments(scope, period):
    return ReportVersion.objects.filter(
        period.during("signed_at"),
        report__case__in=scope.cases,
        kind=VersionKind.AMENDMENT,
    )


def amendment_counts(scope):
    """First issues and all amended versions are separate signing cohorts."""
    originals = _by_month(_originals(scope).filter(scope.during("signed_at")), "signed_at")
    amendments = _by_month(_amendments(scope, scope), "signed_at", "amendment_revision__category")
    return _reason_counts(scope, originals, amendments, "originals")


def _unreplaced_before(end):
    """A correction, void or retraction recorded at or after end does not apply."""
    return Q(replacement__isnull=True) | Q(replacement__recorded_at__gte=end)


def _findings(scope, month=None):
    """One row per flag, using only the history recorded in time for its own month."""
    if month:
        end = Value(month.end)
    else:
        # Newest first. Use the same laboratory boundaries as the links, including
        # a skipped or repeated midnight and the captured month-to-date instant.
        end = Case(
            *(When(recorded_at__gte=m.start, then=Value(m.end)) for m in scope.months[:-1]),
            default=Value(scope.months[-1].end),
        )
    calls = CallEntry.objects.filter(
        _unreplaced_before(OuterRef("cutoff")),
        recorded_at__lt=OuterRef("cutoff"),
        finding_id=OuterRef("pk"),
        kind__in=COMMUNICATIONS,
    ).order_by("first_recorded_at", "first_sequence")
    return (
        CallEntry.objects.filter(
            (month or scope).during("recorded_at"),
            _unreplaced_before(end),
            kind=CallKind.RAISED,
            case__in=scope.cases,
        )
        .alias(cutoff=end)
        .annotate(first_call=Subquery(calls.values("first_recorded_at")[:1]))
    )


def finding_counts(scope):
    """Rank the elapsed intervals and average the middle one or two as exact seconds."""
    rows = {
        month.first: {"all": 0, "communicated": 0, "outstanding": 0, "median_hours": None}
        for month in scope.months
    }
    flags = (
        _findings(scope)
        .order_by()
        .values(month=_month("recorded_at"), elapsed=F("first_call") - F("recorded_at"))
    )
    # Materialize only the two projected columns so ranking and counting share a
    # single lookup per flag. Compile even an empty case scope and keep all values
    # bound. EXTRACT returns numeric, preserving even a half-microsecond mean.
    sql, params = flags.query.get_compiler(connection=connection, elide_empty=False).as_sql()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH flags AS MATERIALIZED ({sql}), ranked AS (
                SELECT month, elapsed,
                       ROW_NUMBER() OVER (PARTITION BY month ORDER BY elapsed NULLS LAST) AS pos,
                       COUNT(elapsed) OVER (PARTITION BY month) AS called
                FROM flags
            )
            SELECT month::date, COUNT(*), called,
                   AVG(EXTRACT(EPOCH FROM elapsed)) FILTER (
                       WHERE pos BETWEEN (called + 1) / 2 AND called / 2 + 1
                   )
            FROM ranked GROUP BY month, called
            """,
            params,
        )
        for first, total, called, seconds in cursor:
            rows[first].update(
                all=total,
                communicated=called,
                outstanding=total - called,
                median_hours=_rate(seconds, 3600, 1) if called else None,
            )
    return list(rows.values())


# Replies to second reviews by the reviewer's answer. The last one has none: it was given before the
# answer was asked for.
REPLY_COHORTS = {
    "all": Q(),
    "agreement": Q(agreement=ReviewAgreement.AGREEMENT),
    "minor": Q(agreement=ReviewAgreement.MINOR),
    "major": Q(agreement=ReviewAgreement.MAJOR),
    "opinion-only": Q(agreement=ReviewAgreement.OPINION_ONLY),
    "not-recorded": Q(agreement__isnull=True),
}


def _replies(scope, period):
    """The replies given in the period, whatever became of their request since."""
    return SecondReviewReply.objects.filter(
        period.during("replied_at"), review__case__in=scope.cases
    )


def reply_counts(scope):
    rows = {month.first: dict.fromkeys(REPLY_COHORTS, 0) for month in scope.months}
    # The totals take names of their own: one called agreement would hide the column it counts.
    totals = {
        f"total_{cohort}": Count("pk", filter=condition)
        for cohort, condition in REPLY_COHORTS.items()
    }
    counted = _replies(scope, scope).order_by().values(month=_month("replied_at"))
    for entry in counted.annotate(**totals):
        rows[entry["month"]] = {cohort: entry[f"total_{cohort}"] for cohort in REPLY_COHORTS}
    return list(rows.values())


def _report_records(scope, month, cohort, reason):
    facts = {"version_number": F("number"), **_case_fields("report__case__")}
    if cohort == "originals":
        return _originals(scope).filter(month.during("signed_at")).values("signed_at", **facts)
    rows = _amendments(scope, month)
    if cohort == "reason":
        rows = rows.filter(amendment_revision__category_id=reason)
    return rows.values(
        "signed_at",
        reason_code=F("amendment_revision__category_code"),
        reason_name=F("amendment_revision__category_name"),
        **facts,
    )


def _case_fields(path=""):
    return {
        "case_pk": F(path + "pk"),
        "case_number": F(path + "number"),
        "demonstration": F(path + "is_demonstration"),
    }


def records(scope, month, metric, cohort, reason=None, group=None):
    """The list's narrow projection, without the case, report or rejection narrative. `group` is
    a (BREAKDOWNS key, record) pair that keeps a turnaround or stage list to one row of the
    breakdown."""
    if metric == "findings":
        groups = {
            "all": Q(),
            "communicated": Q(first_call__isnull=False),
            "outstanding": Q(first_call__isnull=True),
        }
        rows = _findings(scope, month).filter(groups[cohort])
        return rows.values("sequence", "recorded_at", "first_call", **_case_fields("case__"))
    if metric == "second-reviews":
        # Never the question, the reply or who asked and answered.
        return (
            _replies(scope, month)
            .filter(REPLY_COHORTS[cohort])
            .values(
                "replied_at",
                "agreement",
                "review_id",
                request_number=F("review__sequence"),
                type_code=F("review__case__case_type__code"),
                type_name=F("review__case__case_type__name"),
                **_case_fields("review__case__"),
            )
        )
    if metric == "amendments":
        return _report_records(scope, month, cohort, reason)
    if metric == "turnaround":
        rows = _turnaround(scope, month).filter(TURNAROUND_COHORTS[cohort])
        if group:
            by, record = group
            rows = rows.filter(**{f"{BREAKDOWNS[by][0]}_id": record})
        return rows.values(
            "signed_at",
            working_days=F("taken"),
            received_at=F("report__case__received_at"),
            collected_on=F("report__case__collected_on"),
            case_type_id=F("report__case__case_type_id"),
            priority_id=F("report__case__priority_id"),
            **_case_fields("report__case__"),
        )
    if metric == "stages":
        rows = _staged(scope, month).filter(STAGE_COHORTS[cohort])
        if group:
            by, record = group
            rows = rows.filter(**{f"{BREAKDOWNS[by][0]}_id": record})
        return rows.values(
            "signed_at",
            *SPENT,
            received_at=F("report__case__received_at"),
            **_case_fields("report__case__"),
        )
    if metric == "signed":
        return (
            _originals(scope)
            .filter(_signed(month, scope.days)[cohort])
            .values(
                "signed_at",
                received_at=F("report__case__received_at"),
                **_case_fields("report__case__"),
            )
        )
    if metric == "open":
        return (
            _backlog(scope)
            .filter(_open(month, scope.days)[cohort])
            .values("received_at", **_case_fields())
        )
    if metric == "slides":
        rows = (
            _slides(scope)
            .filter(_checked(month)[cohort])
            .annotate(
                checked=Case(When(month.during("checked_at"), then=F("checked_at"))),
                rejected=Case(When(month.during("rejected_at"), then=F("rejected_at"))),
            )
        )
        return rows.alias(event=Coalesce("rejected", "checked")).values(
            "checked",
            "rejected",
            "number",
            "part__designator",
            "block__number",
            **_case_fields("part__case__"),
        )
    if metric == "deficiencies":
        if cohort == "receipts":
            return _receipts(scope.cases, month).values("received_at", **_case_fields())
        rows = _issues(scope.cases, month)
        if cohort == "reason":
            rows = rows.filter(reason_id=reason)
        return rows.values(
            "raised_at",
            "reason_name",
            "reason__code",
            "part__designator",
            **_case_fields("case__"),
        )
    raise ValueError("Unknown quality indicator.")
