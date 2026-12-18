"""Annual counts use recorded work and issued findings, with independent comparisons."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from cases.days import laboratory_date
from cases.tests.issued import cancel_case
from cytology.statistics import UnavailableStatisticsYear, _names, statistics_for
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import cut, done, reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import supervise
from reports.tests.test_cytology_release import diagnose

from .correlation_helpers import correlation_cases as correlation_cases
from .screen_helpers import block, details, direct, screen
from .screen_helpers import checked_direct as checked_direct
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def annual(user, *, at=None, year=None):
    at = at or timezone.now()
    return statistics_for(user, year or laboratory_date(at).year, at)


def comparison(reading, key):
    return [
        (row.screener, row.screener_count, row.laboratory_count)
        for row in reading.rows
        if row.key == key
    ]


def test_interval_and_empty_distributions_use_laboratory_calendar(settings, reviewer):
    settings.TIME_ZONE = "America/New_York"
    now = datetime(2026, 1, 1, 4, 59, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"):
        reading = annual(reviewer, at=now)
        previous = annual(reviewer, at=now, year=2024)
    assert reading.zone == "America/New_York"
    assert reading.year == 2025 and reading.partial and not previous.partial
    assert reading.start == previous.end_exclusive == datetime(2025, 1, 1, 5, tzinfo=UTC)
    assert reading.end_exclusive == reading.calculated_at == now
    assert reading.empty and not reading.demonstration
    assert reading.rows == reading.work + reading.reported
    assert [row.key for row in reading.work] == ["examined", "specimens"]
    assert [row.key for row in reading.reported] == [
        "reported",
        "category",
        "negative",
        "unsatisfactory",
        "unknown",
        "histology",
        "pending",
        "discrepant",
        "changed",
        "earlier",
    ]
    for row in reading.rows:
        assert row.code == row.label == row.screener == ""
        assert row.screener_count is None and row.laboratory_count == 0


def test_unavailable_year_fails_before_counting(reviewer, settings):
    settings.TIME_ZONE = "Asia/Tokyo"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for invalid in (None, "2026", True, -1, 0, 2027, 10000):
        with CaptureQueriesContext(connection) as queries, pytest.raises(ValueError):
            statistics_for(reviewer, invalid, now)
        assert not any("cytology_workload_slides" in query["sql"] for query in queries)
    with CaptureQueriesContext(connection) as queries, pytest.raises(UnavailableStatisticsYear):
        statistics_for(reviewer, 1, now)
    assert not any("cytology_workload_slides" in query["sql"] for query in queries)


def test_display_names_reserve_numeric_suffixes_for_equivalent_legacy_usernames(make_user):
    first = make_user("é-example", first_name="Example")
    second = make_user("legacy-example", first_name="Example")
    User.objects.filter(pk=second.pk).update(username="e\u0301-example")
    literal = make_user("literal", first_name="Example (é-example) [2]")
    chained = make_user("chained", first_name="Example (e\u0301-example) [2]  (literal)")
    with CaptureQueriesContext(connection) as queries:
        labels = _names({first.pk, second.pk, literal.pk, chained.pk})
    assert len(queries) == 1
    assert labels == {
        first.pk: "Example (é-example)",
        second.pk: "Example (e\u0301-example) [2]",
        literal.pk: "Example (é-example) [2] (literal)",
        chained.pk: "Example (e\u0301-example) [2]  (literal) (chained)",
    }


def test_authorization_is_current_even_for_an_empty_year(reviewer, make_user, clinic, supervisor):
    for denied in (
        supervisor,
        make_user("admin", "admin", is_superuser=True),
        supervise(make_user("no-role")),
        supervise(make_user("other-client", "billing", client=clinic)),
        supervise(make_user("inactive", "billing", is_active=False)),
        None,
    ):
        with pytest.raises(PermissionDenied):
            annual(denied)
    assert annual(reviewer).empty
    permission = reviewer.user_permissions.get()
    CapabilityEnd.objects.create(
        user=reviewer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        annual(reviewer)
    reviewer.groups.get().permissions.add(permission)
    assert annual(reviewer).empty
    User.objects.filter(pk=reviewer.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        annual(reviewer)


def test_overlapping_authors_count_cases_and_parts_independently(
    cyto_case,
    cyto_parts,
    screener,
    make_user,
    histotechnologist,
    he,
    reviewer,
    lab,
    signer,
    supervisor,
    synthetic_pdf,
):
    second = make_user("alternate", "cytotechnologist", first_name="Same", last_name="Name")
    a, b = cyto_parts
    for part in cyto_parts:
        details(screener, part, "Unsatisfactory-sounding free text.")
    slides = cut(histotechnologist, cyto_case, block(screener, a), count=2)
    done(histotechnologist, cyto_case, direct(screener, a, he), direct(screener, b, he), *slides)
    screen(screener, cyto_case, "A-1")
    screen(second, cyto_case, "A1")
    screen(screener, cyto_case, "B-1")
    diagnose(cyto_case, signer, supervisor)
    sign(signer, cyto_case)
    User.objects.filter(pk=screener.pk).update(first_name="Same", last_name="Name", is_active=False)
    second.groups.clear()
    reading = annual(reviewer)
    assert not reading.empty
    both = [("Same Name (alternate)", 1, 1), ("Same Name (screener)", 1, 1)]
    for key in ("examined", "reported", "category", "unknown"):
        assert comparison(reading, key) == both
    assert comparison(reading, "specimens") == [
        ("Same Name (alternate)", 1, 2),
        ("Same Name (screener)", 2, 2),
    ]
    assert {(r.code, r.label) for r in reading.work if r.key == "specimens"} == {
        ("NONGYN", "Non-gynecologic cytology")
    }
    assert {r.label for r in reading.reported if r.key == "category"} == {"No structured category"}
    assert all(r.laboratory_count == 0 for r in reading.rows if r.key == "unsatisfactory")
    assert comparison(reading, "earlier") == [("", None, 0)]


def test_void_and_rejected_preparation_stay_in_work_only(
    cyto_case,
    cyto_parts,
    screener,
    make_user,
    histotechnologist,
    he,
    reviewer,
    checked_direct,
    lab,
    signer,
    supervisor,
    synthetic_pdf,
):
    original = screen(screener, cyto_case)
    screen(screener, cyto_case, action="correct", notes="Changed wording.", reason="Correction.")
    screen(screener, cyto_case, action="void", reason="Withdrawn.")
    assert annual(reviewer, at=original.recorded_at).empty
    reading = annual(reviewer)
    assert comparison(reading, "examined") == [("screener", 1, 1)]
    assert comparison(reading, "reported") == [("", None, 0)]
    reject(histotechnologist, cyto_case, checked_direct, to_cut_again=False)
    other = make_user("other-reader", "cytotechnologist")
    details(other, cyto_parts[1])
    done(histotechnologist, cyto_case, *(direct(other, p, he) for p in cyto_parts))
    screen(other, cyto_case, "A-2")
    screen(other, cyto_case, "B-1")
    diagnose(cyto_case, signer, supervisor)
    sign(signer, cyto_case)
    reading = annual(reviewer)
    assert comparison(reading, "specimens") == [("other-reader", 2, 2), ("screener", 1, 2)]
    assert comparison(reading, "reported") == [("other-reader", 1, 1)]


def test_cancelled_work_is_outside_annual_scope(
    reviewer, cyto_case, checked_direct, screener, accessioner
):
    screen(screener, cyto_case)
    assert not annual(reviewer).empty
    cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Cancelled example.")
    assert annual(reviewer).empty


def test_histology_candidate_uses_original_author(correlation_cases, reviewer):
    correlation_cases.flagged()
    correlation_cases.surgery()
    reading = annual(reviewer)
    assert comparison(reading, "pending") == [("screener", 1, 1)]
    assert comparison(reading, "histology") == [("screener", 0, 0)]
