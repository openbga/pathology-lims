"""Annual comparisons by examination year and by original issue year.

The aggregates return counts by author and counts for the whole laboratory.
Case, part and review keys stay in PostgreSQL. Authors can share the same work.
"""

import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime

from django.conf import settings
from django.db import connection
from django.db.models import F

from accounts.models import User
from cases.days import day_start, laboratory_date
from cases.selectors import readable_cases
from catalog.models import CaseKind
from core import demo
from core.concurrency import one_reading
from core.models import Lab
from core.signoffs import name_of
from reports.models import ReportVersion

from . import correlation_selectors
from .models import CorrelationKind, CorrelationOutcome

_WORK = {
    "examined": "Cases examined",
    "specimens": "Specimens by case type",
}
_REPORTED = {
    "reported": "Cases first reported",
    "category": "Reported cases by category",
    "negative": "Negative",
    "unsatisfactory": "Unsatisfactory",
    "unknown": "Unsatisfactory status unknown",
    "histology": "Flagged cases with histology",
    "pending": "Pending association",
    "discrepant": "Discrepant cases",
    "changed": "Changed from negative",
    "earlier": "Earlier reports without screening records",
}


@dataclass(frozen=True)
class Row:
    key: str
    measure: str
    code: str
    label: str
    screener: str
    screener_count: int | None
    laboratory_count: int


@dataclass(frozen=True)
class Statistics:
    year: int
    zone: str
    start: datetime
    end_exclusive: datetime
    calculated_at: datetime
    partial: bool
    demonstration: bool
    empty: bool
    work: tuple[Row, ...]
    reported: tuple[Row, ...]

    @property
    def rows(self):
        return self.work + self.reported


class UnavailableStatisticsYear(ValueError):
    """The laboratory's year bounds cannot be represented as UTC datetimes."""


def _bounds(year, now):
    current = laboratory_date(now).year
    if type(year) is not int or not 1 <= year <= current:
        raise ValueError("Choose a laboratory year through the current year.")
    try:
        start = day_start(date(year, 1, 1))
        end = now.astimezone(UTC) if year == current else day_start(date(year + 1, 1, 1))
    except OverflowError as error:
        raise UnavailableStatisticsYear(
            "This year is unavailable in the laboratory time zone."
        ) from error
    return start, end, year == current


def _sql(rows):
    return rows.order_by().query.get_compiler(connection=connection, elide_empty=False).as_sql()


def _activity(cases, start, end, counts):
    scope, params = _sql(
        cases.values(case_id=F("pk"), code=F("case_type__code"), kind=F("case_type__kind"))
    )
    # Only current-year parts need a search for an earlier examination. A later
    # primary on another slide of the same part can never start a new specimen.
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH work AS (
                SELECT w.user_id, w.case_id, w.route, w.slide_id, c.code, c.kind
                FROM cytology_workload_slides w JOIN ({scope}) c ON c.case_id = w.case_id
                WHERE w.recorded_at >= %s AND w.recorded_at < %s
            ), parts AS (
                SELECT DISTINCT w.user_id, w.case_id, w.code, w.kind, s.part_id
                FROM work w JOIN histology_slide s ON s.id = w.slide_id
                WHERE w.route IN ('gynecologic', 'non_gynecologic')
            )
            SELECT 'examined', '', '', user_id, count(DISTINCT case_id)
            FROM work GROUP BY ROLLUP(user_id)
            UNION ALL
            SELECT 'specimens', p.code, p.kind, p.user_id, count(DISTINCT p.part_id)
            FROM parts p
            WHERE NOT EXISTS (
                SELECT FROM cytology_workload_slides prior
                JOIN histology_slide s ON s.id = prior.slide_id
                WHERE prior.case_id = p.case_id AND s.part_id = p.part_id
                  AND prior.route IN ('gynecologic', 'non_gynecologic')
                  AND prior.recorded_at < %s
            )
            GROUP BY p.code, p.kind, ROLLUP(p.user_id)
            """,
            [*params, start, end, start],
        )
        for key, code, kind, author, total in cursor:
            counts[key, code, CaseKind(kind).label if kind else ""][author] = total


def _outcomes(originals, counts):
    scope, params = _sql(originals.values("report_id", case_id=F("report__case_id")))
    # The release and its linked decision are fixed. Only a signed interpretation
    # amendment, including one correcting an addendum, changes the category.
    # For a non-gynecologic issue the locked roster fixes the contributing heads.
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH originals AS ({scope}), amendments AS (
                SELECT DISTINCT ON (v.report_id) v.report_id,
                       (a.amendment_values ->> 'gynecology:interpretation')::bigint AS revision
                FROM originals o JOIN reports_reportversion v ON v.report_id = o.report_id
                JOIN reports_amendmentrevision a ON a.id = v.amendment_revision_id
                WHERE a.amendment_values ? 'gynecology:interpretation'
                ORDER BY v.report_id, v.sequence DESC
            ), issued AS (
                SELECT o.case_id, s.recorded_by_id AS author, i.code, i.wording, i.is_negative,
                       i.is_unsatisfactory, i.requires_correlation,
                       p.is_negative AND NOT r.is_negative AND p.choice_id <> r.choice_id
                           AND d.choice_id = r.choice_id AS changed
                FROM originals o JOIN cytology_gynecologyworkflow w ON w.case_id = o.case_id
                JOIN reports_gynecologyrelease g ON g.case_id = w.case_id
                JOIN cytology_gynecologyscreen s ON s.id = g.screen_id
                JOIN catalog_gynecologychoicerevision p ON p.id = s.interpretation_id
                LEFT JOIN amendments a ON a.report_id = o.report_id
                JOIN catalog_gynecologychoicerevision i
                  ON i.id = coalesce(a.revision, g.effective_interpretation_id)
                LEFT JOIN cytology_rescreenresult result ON result.id = g.result_id
                LEFT JOIN cytology_rescreendecision decision ON decision.id = g.decision_id
                  AND decision.result_id = result.id
                LEFT JOIN catalog_gynecologychoicerevision r ON r.id = result.interpretation_id
                LEFT JOIN catalog_gynecologychoicerevision d ON d.id = decision.interpretation_id
                UNION ALL
                SELECT DISTINCT o.case_id, s.recorded_by_id, '', 'No structured category',
                                false, NULL::boolean, false, false
                FROM originals o JOIN cytology_workflow w ON w.case_id = o.case_id
                CROSS JOIN LATERAL cytology_screen_preparations(w.case_id) prep
                JOIN cytology_screening s ON s.id = prep.head_id
                WHERE prep.active AND prep.covered
            )
            SELECT code, wording, author, count(DISTINCT case_id),
                   count(DISTINCT case_id) FILTER (WHERE is_negative),
                   count(DISTINCT case_id) FILTER (WHERE is_unsatisfactory),
                   count(DISTINCT case_id) FILTER (WHERE is_unsatisfactory IS NULL),
                   count(DISTINCT case_id) FILTER (WHERE changed),
                   bool_or(requires_correlation)
            FROM issued GROUP BY ROLLUP((code, wording)), ROLLUP(author)
            """,
            params,
        )
        flagged = False
        for (
            code,
            label,
            author,
            total,
            negative,
            unsatisfactory,
            unknown,
            changed,
            marked,
        ) in cursor:
            if code is not None:
                counts["category", code, label][author] = total
                continue
            counts["reported", "", ""][author] = total
            counts["negative", "", ""][author] = negative
            counts["unsatisfactory", "", ""][author] = unsatisfactory
            counts["unknown", "", ""][author] = unknown
            counts["changed", "", ""][author] = changed
            if author is None:
                flagged = marked
        return flagged


def _histology(reader, originals, sealed, counts):
    pairs = correlation_selectors._rows(reader).filter(
        current=True,
        kind=CorrelationKind.HISTOLOGY,
        trigger_case_id__in=originals.values("report__case_id"),
    )
    if not sealed:
        pairs = pairs.filter(is_demonstration=False)  # either side marks a pair
    scope, params = _sql(pairs.values("trigger_case_id", "review_id"))
    # Collapse peers first. Even one associated peer settles the case for this
    # comparison, regardless of how many other candidates still await review.
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH peers AS (
                SELECT p.trigger_case_id, bool_or(p.review_id IS NULL) AS waiting,
                       bool_or(r.outcome = %s) AS agreement,
                       bool_or(r.outcome IN (%s, %s)) AS discrepancy
                FROM ({scope}) p LEFT JOIN cytology_correlationreview r ON r.id = p.review_id
                GROUP BY p.trigger_case_id
            )
            SELECT s.recorded_by_id,
                   count(*) FILTER (WHERE agreement OR discrepancy),
                   count(*) FILTER (WHERE waiting AND (agreement OR discrepancy) IS NOT TRUE),
                   count(*) FILTER (WHERE discrepancy)
            FROM peers JOIN reports_gynecologyrelease g ON g.case_id = peers.trigger_case_id
            JOIN cytology_gynecologyscreen s ON s.id = g.screen_id
            GROUP BY ROLLUP(s.recorded_by_id)
            """,
            [
                CorrelationOutcome.AGREEMENT,
                CorrelationOutcome.MINOR,
                CorrelationOutcome.MAJOR,
                *params,
            ],
        )
        for author, associated, pending, discrepant in cursor:
            counts["histology", "", ""][author] = associated
            counts["pending", "", ""][author] = pending
            counts["discrepant", "", ""][author] = discrepant


def _name_key(name):
    return unicodedata.normalize("NFC", " ".join(name.split()))


def _names(authors):
    people = User.objects.filter(pk__in=authors).only("first_name", "last_name", "username")
    names = {person.pk: name_of(person) for person in people}
    keys = {pk: _name_key(name) for pk, name in names.items()}
    frequencies = Counter(keys.values())
    reserved = set()
    # A base key sorts before its expansions. Reserve each display label before
    # processing a literal name that could look like that expansion.
    for person in sorted(people, key=lambda person: (keys[person.pk], person.pk)):
        label, key = names[person.pk], keys[person.pk]
        if frequencies[key] > 1 or key in reserved:
            label = f"{label} ({person.username})"
            key = _name_key(label)
        candidate = label
        suffix = 2
        while key in reserved:
            candidate = f"{label} [{suffix}]"
            key = _name_key(candidate)
            suffix += 1
        names[person.pk] = candidate
        reserved.add(key)
    return names


def _rows(measures, authors, names, counts):
    people = sorted(authors, key=names.get)
    for key, measure in measures.items():
        dimensions = sorted((code, label) for item, code, label in counts if item == key)
        for code, label in dimensions or [("", "")]:
            totals = counts[key, code, label]
            laboratory = totals.get(None, 0)
            if not people or key == "earlier":
                yield Row(key, measure, code, label, "", None, laboratory)
            else:
                for person in people:
                    yield Row(
                        key, measure, code, label, names[person], totals.get(person, 0), laboratory
                    )


@one_reading()
def statistics_for(reader, year, now):
    """Count in one reading, rechecking current staff and explicit supervision access."""
    reader = correlation_selectors._reader(reader)
    start, end, partial = _bounds(year, now)
    cases = readable_cases(reader)
    lab = Lab.objects.only("name").filter(pk=1).first()
    sealed = lab is not None and demo.is_sealed(lab)
    if not sealed:
        cases = cases.filter(is_demonstration=False)
    originals = ReportVersion.objects.filter(
        report__case__in=cases,
        report__case__case_type__kind__in=(CaseKind.GYN_CYTOLOGY, CaseKind.NONGYN_CYTOLOGY),
        sequence=1,
        signed_at__gte=start,
        signed_at__lt=end,
    )
    counts = defaultdict(dict)
    _activity(cases, start, end, counts)
    if _outcomes(originals, counts):
        _histology(reader, originals, sealed, counts)
    earlier = originals.filter(
        report__case__gynecology_workflow__isnull=True,
        report__case__cytology_workflow__isnull=True,
    ).count()
    counts["earlier", "", ""][None] = earlier
    examined = counts["examined", "", ""].keys() - {None}
    reported = counts["reported", "", ""].keys() - {None}
    names = _names(examined | reported)
    return Statistics(
        year=year,
        zone=settings.TIME_ZONE,
        start=start,
        end_exclusive=end,
        calculated_at=now.astimezone(UTC),
        partial=partial,
        demonstration=sealed,
        empty=not (examined or reported or earlier),
        work=tuple(_rows(_WORK, examined, names, counts)),
        reported=tuple(_rows(_REPORTED, reported, names, counts)),
    )
