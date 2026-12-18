"""Monthly counts and patient-free lists using the same effective consultations."""

from dataclasses import dataclass
from datetime import timedelta

from django.contrib.postgres.aggregates import BitXor
from django.db.models import (
    Case,
    CharField,
    Count,
    DateTimeField,
    F,
    Func,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, TruncDate, TruncMonth

from cases.days import laboratory_zone
from reports.call_models import COMMUNICATIONS
from reports.models import ReportVersion, VersionKind

from .models import Outcome, Receipt, Result

TIMING_COHORTS = {
    "all": "All consultations",
    "reported": "Reported",
    "awaiting-report": "Pending report",
    "within": "Within target",
}
OUTCOME_COHORTS = {
    **dict(Outcome.choices),
    "awaiting-correlation": "Pending correlation",
}


def _effective_at(path, cutoff):
    """A row in an append-only chain before its successor takes effect."""
    return Q(**{f"{path}recorded_at__lte": cutoff}) & (
        Q(**{f"{path}replacement__isnull": True})
        | Q(**{f"{path}replacement__recorded_at__gt": cutoff})
    )


def _reported_at(cutoff):
    calls = Result.objects.filter(
        _effective_at("", cutoff),
        _effective_at("call__", cutoff),
        receipt_id=OuterRef("pk"),
        call__kind__in=COMMUNICATIONS,
        call__occurred_at__lte=cutoff,
    )
    return Subquery(calls.order_by().values("call__occurred_at")[:1])


class _SignedConsultationFact(Func):
    """Read one typed field for a consultation number from the signed projection."""

    def as_sql(self, compiler, connection, **extra_context):
        content, number = self.get_source_expressions()
        content_sql, content_params = compiler.compile(content)
        number_sql, number_params = compiler.compile(number)
        field = self.extra["field"]
        return (
            f"""(SELECT consultation.{field}
                 FROM jsonb_to_recordset({content_sql}::jsonb #> '{{intraoperative,entries}}')
                      AS consultation(number integer, outcome text, reported_at timestamptz)
                 WHERE consultation.number = {number_sql})""",
            (*content_params, *number_params),
        )


def _signed_fact(cutoff, field, output_field):
    # Supplements copy the shared findings without changing them.
    fact = _SignedConsultationFact(
        F("content"), OuterRef("entry__number"), field=field, output_field=output_field
    )
    signed = (
        ReportVersion.objects.filter(
            report__case_id=OuterRef("entry__case_id"),
            signed_at__lte=cutoff,
            kind__in=(VersionKind.ORIGINAL, VersionKind.AMENDMENT),
        )
        .annotate(fact=fact)
        .order_by("-sequence")
    )
    return Subquery(signed.values("fact")[:1])


def _report_time(cutoff):
    return Coalesce(_signed_fact(cutoff, "reported_at", DateTimeField()), _reported_at(cutoff))


def _receipts(scope, cutoff, period):
    return (
        Receipt.objects.filter(
            period.during("received_at"),
            _effective_at("", cutoff),
            entry__case__in=scope.cases,
            voided=False,
        )
        .order_by()
        .annotate(
            reported_at=_report_time(cutoff),
            outcome=_signed_fact(cutoff, "outcome", CharField()),
        )
    )


def _timing(rows, minutes):
    return rows.alias(elapsed=F("reported_at") - F("received_at")).annotate(
        timing=Case(
            When(elapsed__lte=timedelta(minutes=minutes), then=Value("within")),
            When(reported_at__isnull=False, then=Value("after")),
            default=Value("awaiting-report"),
        )
    )


@dataclass(frozen=True)
class Tally:
    total: int = 0
    checksum: int = 0

    def __add__(self, other):
        return Tally(self.total + other.total, self.checksum ^ other.checksum)


def _aggregates():
    # Each receipt revision occurs once. XOR of fixed-size hashes is independent
    # of row order and combines the disjoint timing groups without fetching rows.
    # Epoch seconds keep the exact instant across database session time zones.
    epoch = "EXTRACT(EPOCH FROM %(expressions)s)"
    row_hash = Func(
        "pk",
        Func("received_at", template=epoch),
        Func("reported_at", template=epoch),
        "outcome",
        template=(
            "('x' || encode(sha256(convert_to(jsonb_build_array(%(expressions)s)::text, "
            "'UTF8')), 'hex'))::bit(256)"
        ),
        output_field=CharField(),
    )
    return {"total": Count("pk"), "bits": BitXor(row_hash)}


def tally(rows):
    """Compare the entire authorized selection before the grid narrows it."""
    result = rows.aggregate(**_aggregates())
    return Tally(result["total"], int(result["bits"] or "0", 2))


def _grouped(rows, category):
    groups = (
        rows.values(category, month=TruncMonth(TruncDate("received_at", tzinfo=laboratory_zone())))
        .annotate(**_aggregates())
        .values_list("month", category, "total", "bits")
    )
    for month, group, total, bits in groups:
        yield month, group, Tally(total, int(bits, 2))


def timing_counts(scope):
    cutoff = scope.months[0].end
    totals = {month.first: dict.fromkeys(TIMING_COHORTS, Tally()) for month in scope.months}
    rows = _timing(_receipts(scope, cutoff, scope), scope.minutes)
    for month, timing, count in _grouped(rows, "timing"):
        tally = totals[month]
        tally["all"] += count
        if timing != "awaiting-report":
            tally["reported"] += count
        if timing != "after":
            tally[timing] = count
    return list(totals.values())


def outcome_counts(scope):
    cutoff = scope.months[0].end
    totals = {month.first: dict.fromkeys(OUTCOME_COHORTS, Tally()) for month in scope.months}
    rows = _receipts(scope, cutoff, scope)
    for month, outcome, count in _grouped(rows, "outcome"):
        totals[month][outcome or "awaiting-correlation"] = count
    return list(totals.values())


def records(scope, period, cutoff, cohort):
    rows = _receipts(scope, cutoff, period)
    if cohort in TIMING_COHORTS:
        rows = _timing(rows, scope.minutes)
        if cohort == "reported":
            rows = rows.exclude(timing="awaiting-report")
        elif cohort != "all":
            rows = rows.filter(timing=cohort)
    if cohort == "awaiting-correlation":
        rows = rows.filter(outcome__isnull=True)
    elif cohort in OUTCOME_COHORTS:
        rows = rows.filter(outcome=cohort)
    return rows.values(
        "received_at",
        "reported_at",
        "outcome",
        case_pk=F("entry__case_id"),
        case_number=F("entry__case__number"),
        demonstration=F("entry__case__is_demonstration"),
        consultation_number=F("entry__number"),
        part=F("entry__part__designator"),
    )
