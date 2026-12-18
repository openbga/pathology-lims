"""Boundaries, historical gaps, readable scope and the query budget for annual statistics."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import AccessRecord
from cytology.correlation import record_review
from histology.tests.conftest import demonstration_patient as demonstration_patient
from histology.tests.conftest import he as he
from histology.tests.test_rejected_slides import seal
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import issue
from reports.tests.test_gynecology_gates import local_type as local_type
from reports.tests.test_readers import tamper

from .correlation_helpers import correlation_cases as correlation_cases
from .primary_helpers import screen
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import screen as non_gynecologic
from .test_correlation import form as review_form
from .test_statistics import annual, comparison
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def test_another_primary_at_local_new_year_is_new_work_but_the_same_specimen(
    settings, reviewer, cyto_case, checked_direct, screener, make_user
):
    first = non_gynecologic(screener, cyto_case)
    non_gynecologic(screener, cyto_case, action="void", reason="Withdrawn example.")
    other = make_user("other", "cytotechnologist")
    second = non_gynecologic(other, cyto_case, reason="New examination.")
    settings.TIME_ZONE = "America/New_York"
    boundary = datetime(2025, 1, 1, 5, tzinfo=UTC)
    # Screening uses the server clock. Move only the synthetic timestamps in
    # this rolled-back test to exercise the real database view across years.
    tamper(
        "UPDATE cytology_screening SET recorded_at = %s WHERE id = %s",
        [boundary - timedelta.resolution, first.pk],
    )
    tamper("UPDATE cytology_screening SET recorded_at = %s WHERE id = %s", [boundary, second.pk])
    earlier = annual(reviewer, at=boundary, year=2024)
    assert comparison(earlier, "examined") == [("screener", 1, 1)]
    assert comparison(earlier, "specimens") == [("screener", 1, 1)]
    assert annual(reviewer, at=boundary).empty
    later = annual(reviewer, at=boundary + timedelta.resolution)
    assert comparison(later, "examined") == [("other", 1, 1)]
    assert comparison(later, "specimens") == [("other", 0, 0)]
    assert annual(reviewer, year=2023).empty


def test_original_year_keeps_later_issued_finding_and_associated_peer(
    settings, correlation_cases, reviewer, signer
):
    settings.TIME_ZONE = "Asia/Tokyo"
    original = correlation_cases.negative()
    correction = amendment(
        signer,
        original.report.case,
        original,
        values=[("gynecology:interpretation", str(correlation_cases.flagged_choice.pk))],
    )
    peer = correlation_cases.surgery()
    record_review(**review_form(signer, (correction, peer)))
    boundary = datetime(2024, 12, 31, 15, tzinfo=UTC)
    tamper(
        "UPDATE cytology_gynecologyscreen SET recorded_at = %s WHERE case_id = %s",
        [boundary - timedelta(seconds=2), original.report.case_id],
    )
    tamper(
        "UPDATE cytology_rescreenresult SET recorded_at = %s WHERE case_id = %s",
        [boundary - timedelta(seconds=1), original.report.case_id],
    )
    tamper("UPDATE reports_reportversion SET signed_at = %s WHERE id = %s", [boundary, original.pk])
    earlier = annual(reviewer, year=2024)
    assert comparison(earlier, "examined") == [
        ("independent-reviewer", 1, 1),
        ("screener", 1, 1),
    ]
    assert comparison(earlier, "reported") == [("", None, 0)]
    issued = annual(reviewer, year=2025)
    assert comparison(issued, "examined") == [("", None, 0)]
    assert comparison(issued, "reported") == [("screener", 1, 1)]
    assert comparison(issued, "histology") == [("screener", 1, 1)]
    assert comparison(issued, "negative") == [("screener", 0, 0)]
    assert comparison(issued, "changed") == [("screener", 0, 0)]
    assert annual(reviewer).empty


def test_pre_workflow_reports_of_either_kind_count_only_as_a_laboratory_gap(
    correlation_cases, signer, reviewer, nongyn, local_type
):
    # Simulate the original accession predating the two workflow markers.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE cases_case DISABLE TRIGGER cytology_workflow_accession")
        cursor.execute("ALTER TABLE cases_case DISABLE TRIGGER cytology_gynecology_accession")
        for case_type in (nongyn, local_type):
            original = correlation_cases.surgery(case_type=case_type)
            addendum(signer, original.report.case, original)
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE cases_case ENABLE TRIGGER cytology_gynecology_accession")
        cursor.execute("ALTER TABLE cases_case ENABLE TRIGGER cytology_workflow_accession")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    correlation_cases.surgery()
    reading = annual(reviewer)
    assert not reading.empty
    assert comparison(reading, "earlier") == [("", None, 2)]
    for row in reading.rows[:-1]:
        assert row.laboratory_count == 0 and not row.screener and row.screener_count is None


@pytest.mark.django_db(transaction=True)
def test_structured_release_before_rescreening_keeps_its_recorded_category(
    correlation_cases, supervisor, reviewer, screener
):
    from reports.tests.gynecology_helpers import issue_before_rescreen
    from reports.tests.test_review_round1_storage import restore_release

    from .primary_helpers import choices, grant

    case = correlation_cases.examined()
    interpretation, adequacy = choices(supervisor, suffix="OLD")
    grant(supervisor, screener)
    screen(screener, case, interpretation, adequacy)
    with restore_release():
        issue_before_rescreen(screener, case)
    reading = annual(reviewer)
    assert comparison(reading, "earlier") == [("", None, 0)]
    assert comparison(reading, "negative") == [("screener", 1, 1)]
    assert comparison(reading, "unknown") == [("screener", 1, 1)]
    assert comparison(reading, "changed") == [("screener", 0, 0)]
    assert [(r.code, r.label) for r in reading.rows if r.key == "category"] == [
        (interpretation.code, interpretation.wording)
    ]


def test_demonstration_examinations_are_visible_only_when_sealed(
    correlation_cases, demonstration_patient, supervisor, lab, screener, reviewer
):
    correlation_cases.flagged()
    case = correlation_cases.examined(patient=demonstration_patient, demonstration=True)
    screen(screener, case, correlation_cases.flagged_choice, correlation_cases.adequacy)
    mixed = annual(reviewer)
    assert not mixed.demonstration and comparison(mixed, "examined") == [("screener", 1, 1)]
    seal(lab, supervisor)
    sealed = annual(reviewer)
    assert sealed.demonstration and comparison(sealed, "examined") == [("screener", 2, 2)]
    assert comparison(sealed, "specimens") == [("screener", 2, 2)]
    assert mixed.reported == sealed.reported


def test_counts_match_workload_and_queries_stay_bounded_with_more_cases_and_authors(
    correlation_cases, reviewer, signer, make_user, patient
):
    first = correlation_cases.flagged()
    peer = correlation_cases.surgery()
    record_review(**review_form(signer, (first, peer)))
    with CaptureQueriesContext(connection) as few:
        single = annual(reviewer)
    assert comparison(single, "histology") == [("screener", 1, 1)]
    # The third name matches the first label after adding a username.
    people = [
        make_user("one", "cytotechnologist", first_name="Zoë   Example"),
        make_user("two", "cytotechnologist", first_name="Zoe\u0308 Example"),
        make_user("three", "cytotechnologist", first_name="Zoë Example (one)"),
    ]
    for person in people:
        for _ in range(2):
            case = correlation_cases.examined()
            screen(person, case, correlation_cases.flagged_choice, correlation_cases.adequacy)
            correlation_cases.assign(case)
            issue(signer, case)
    correlation_cases.surgery()
    before = AccessRecord.objects.count()
    with CaptureQueriesContext(connection) as many:
        reading = annual(reviewer)
    assert len(many) == len(few) <= 11
    assert AccessRecord.objects.count() == before
    for query in many:
        assert not any(
            column in query["sql"]
            for column in (
                '"content"',
                '"pdf"',
                '"site_text"',
                '"notes"',
                '"reason"',
                '"cause"',
                '"patient_id"',
                '"number"',
                "reports_amendmentdraft",
            )
        )
    for value in (first.number, first.report.case.number, patient.number, "Zzcasefamily"):
        assert value not in repr(reading)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(DISTINCT case_id) FROM cytology_workload_slides "
            "WHERE recorded_at >= %s AND recorded_at < %s",
            [reading.start, reading.end_exclusive],
        )
        (total,) = cursor.fetchone()
    rows = comparison(reading, "examined")
    assert total == 7
    assert rows == sorted(
        [
            ("Zoë   Example (one)", 2, 7),
            ("Zoe\u0308 Example (two)", 2, 7),
            ("Zoë Example (one) (three)", 2, 7),
            ("screener", 1, 7),
        ]
    )
    assert comparison(reading, "reported") == rows
    assert comparison(reading, "pending") == [
        (name, 0 if name == "screener" else 2, 6) for name, _, _ in rows
    ]
    assert comparison(reading, "histology") == [
        (name, int(name == "screener"), 1) for name, _, _ in rows
    ]
