"""Authorized workload projections use captured slides and the write guard's exact count."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import day_start, laboratory_date
from cases.tests.issued import cancel_case
from cytology.workload import assess_limit, declare_day, save_policy
from cytology.workload_models import MONTHS_MAX
from cytology.workload_selectors import (
    assessment_for,
    day_for,
    limits_for,
    missing_days,
    missing_summary,
    policy_for,
    rolling_summary,
)
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he

from . import primary_helpers
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import screen

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("workload-admin", "admin")


@pytest.fixture
def supervision_grant():
    return Permission.objects.get(
        codename=SUPERVISE_CYTOLOGY_CAPABILITY, content_type__app_label="accounts"
    )


@pytest.fixture
def workload_supervisor(make_user, supervision_grant):
    user = make_user("workload-supervision", "billing", first_name="Example", last_name="Reviewer")
    user.user_permissions.add(supervision_grant)
    return user


def setup_limit(admin, workload_supervisor, screener, *, maximum=65, months=6, assessed_on=None):
    save_policy(actor=admin, maximum=maximum, review_months=months, expected_revision=0)
    assess_limit(
        actor=workload_supervisor,
        user_id=screener.pk,
        limit=maximum,
        assessed_on=assessed_on or laboratory_date(timezone.now()),
        expected_revision=0,
    )


def test_captured_children_count_across_routes_and_survive_correction_move_and_cancel(
    admin,
    screener,
    cyto_case,
    checked_direct,
    workload_supervisor,
    histotechnologist,
    accessioner,
    accession_args,
    supervisor,
    he,
    other_patient,
):
    assert policy_for(admin) == ()
    first = screen(screener, cyto_case, notes="Synthetic screening narrative.")
    screen(
        screener, cyto_case, action="correct", notes="Revised synthetic note.", reason="Wording."
    )
    screen(screener, cyto_case, action="void", reason="Example void.")
    second = screen(screener, cyto_case, reason="Repeat after the void.")
    gyn = primary_helpers.ready_case(accessioner, accession_args, screener, histotechnologist, he)
    interpretation, adequacy = primary_helpers.choices(supervisor)
    primary = primary_helpers.screen(screener, gyn, interpretation, adequacy)
    revised, _ = primary_helpers.choices(supervisor, suffix="REV")
    primary_helpers.screen(
        screener, gyn, revised, adequacy, action="correct", reason="Clarification."
    )
    move(supervisor, cyto_case.pk, other_patient)
    cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Cancelled example.")
    now = timezone.now()
    reading = day_for(workload_supervisor, screener.pk, laboratory_date(now), now)
    assert [
        (row.route, row.screening_id, row.case_number, row.slide_count) for row in reading.events
    ] == [
        ("gynecologic", primary.pk, gyn.number, 2),
        ("non_gynecologic", second.pk, cyto_case.number, 1),
        ("non_gynecologic", first.pk, cyto_case.number, 1),
    ]
    assert reading.events == reading.rolling_events
    assert reading.state.slide_count == 4
    assert reading.state.allowance is None
    assert "Synthetic screening narrative" not in repr(reading)
    assert "Revised synthetic note" not in repr(reading)


def test_policy_proration_readings_preserve_exact_cap_and_rolling_boundary(
    admin, workload_supervisor, screener, cyto_case, checked_direct
):
    today = laboratory_date(timezone.now())
    setup_limit(admin, workload_supervisor, screener)
    declare_day(actor=screener, day=today, hours=Decimal("4"), expected_revision=0)
    screened = screen(screener, cyto_case)
    now = timezone.now()
    reading = day_for(screener, screener.pk, today, now)
    (state, demonstration) = rolling_summary(screener, now)
    assert state == reading.state == reading.current
    assert demonstration == 0
    assert (state.slide_count, state.maximum, state.personal_limit, state.hours) == (1, 65, 65, 4)
    assert (state.allowance, state.remaining, state.excess) == (32, 31, 0)

    save_policy(
        actor=admin, maximum=3, review_months=6, expected_revision=1, reason="Example reduction."
    )
    lowered, _ = rolling_summary(screener, timezone.now())
    assert (lowered.allowance, lowered.remaining, lowered.excess) == (1, 0, 0)
    declare_day(
        actor=screener,
        day=today,
        hours=Decimal("0.01"),
        expected_revision=1,
        reason="Example hours correction.",
    )
    excess, _ = rolling_summary(screener, timezone.now())
    assert (excess.allowance, excess.remaining, excess.excess) == (0, 0, 1)

    expires = screened.recorded_at + timedelta(hours=24)
    before, _ = rolling_summary(screener, expires - timedelta.resolution)
    at, _ = rolling_summary(screener, expires)
    assert before.slide_count == 1
    assert at.slide_count == 0
    cutoff_reading = day_for(screener, screener.pk, laboratory_date(expires), expires)
    assert cutoff_reading.rolling_events == ()


def test_late_hours_and_backdated_assessment_keep_evidence_of_what_was_available(
    admin, workload_supervisor, screener
):
    today = laboratory_date(timezone.now())
    earlier = today - timedelta(days=1)
    declare_day(
        actor=screener,
        day=earlier,
        hours=Decimal("6.25"),
        note="Example declaration.",
        expected_revision=0,
    )
    now = timezone.now()
    before_setup = day_for(screener, screener.pk, earlier, now)
    assert before_setup.state.hours is None
    assert before_setup.current.hours == Decimal("6.25")
    assert before_setup.current.allowance is None
    assert before_setup.declarations[0].note == "Example declaration."

    setup_limit(admin, workload_supervisor, screener, assessed_on=earlier)
    declare_day(
        actor=screener,
        day=earlier,
        hours=Decimal("2.5"),
        note="Revised example declaration.",
        expected_revision=1,
        reason="Changed the total.",
    )
    now = timezone.now()
    reading = day_for(screener, screener.pk, earlier, now)
    assert reading.state.maximum is None and reading.state.assessed_on is None
    assert reading.state.hours is None and reading.state.allowance is None
    assert (reading.current.assessed_on, reading.current.allowance) == (earlier, 20)
    assert [
        (row.sequence, row.recorded_by, row.hours, row.reason) for row in reading.declarations
    ] == [
        (2, screener.username, Decimal("2.5"), "Changed the total."),
        (1, screener.username, Decimal("6.25"), ""),
    ]
    assert reading.assessments[0].recorded_by == "Example Reviewer"
    assert reading.policies[0].recorded_by == admin.username
    assert assessment_for(workload_supervisor, screener.pk).assessments == reading.assessments
    assert policy_for(admin) == reading.policies


def test_missing_days_include_note_only_upgrades_and_exactly_fourteen_local_dates(
    screener, cyto_case, checked_direct
):
    screened = screen(screener, cyto_case)
    date_of_work = laboratory_date(screened.recorded_at)
    declare_day(actor=screener, day=date_of_work, hours=None, expected_revision=0, note="Example.")
    now = timezone.now()
    (missing,) = missing_days(screener, now)
    assert (missing.day, missing.slide_count, missing.demonstration) == (date_of_work, 1, False)
    assert missing_summary(screener, now) == (1, 0)

    expires = day_start(date_of_work + timedelta(days=14))
    assert missing_days(screener, expires - timedelta.resolution) == (missing,)
    assert missing_days(screener, expires) == ()
    declare_day(
        actor=screener,
        day=date_of_work,
        hours=Decimal("0"),
        expected_revision=1,
        reason="Zero hours in the example.",
    )
    now = timezone.now()
    reading = day_for(screener, screener.pk, date_of_work, now)
    assert reading.state.hours == reading.current.hours == 0
    assert reading.state.allowance is None
    assert missing_days(screener, now) == ()


@pytest.mark.parametrize(("day", "length"), [(date(2025, 3, 9), 23), (date(2025, 11, 2), 25)])
def test_day_bounds_follow_the_laboratory_clock(settings, screener, day, length):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override("Pacific/Honolulu"):
        reading = day_for(screener, screener.pk, day, timezone.now())
    assert reading.day_hours == length
    assert reading.end - reading.start == timedelta(hours=length)
    assert reading.at == reading.end - timedelta.resolution


def test_dates_that_are_future_skipped_or_unrepresentable_return_404(settings, screener):
    settings.TIME_ZONE = "Pacific/Apia"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for unavailable in (date(2011, 12, 30), date.max, "2025-04-01", None):
        with pytest.raises(Http404):
            day_for(screener, screener.pk, unavailable, now)
    settings.TIME_ZONE = "Asia/Tokyo"
    with pytest.raises(Http404):
        day_for(screener, screener.pk, date.min, now)


def test_supervision_and_policy_access_follow_current_roles_grants_and_account_scope(
    make_user, admin, screener, supervision_grant, workload_supervisor, clinic
):
    now = timezone.now()
    today = laboratory_date(now)
    outsider = make_user("workload-portal", "cytotechnologist", client=clinic)
    outsider.user_permissions.add(supervision_grant)
    peer = make_user("workload-peer", "cytotechnologist")
    for denied in (outsider, peer, admin):
        with pytest.raises(PermissionDenied):
            day_for(denied, screener.pk, today, now)
        with pytest.raises(PermissionDenied):
            limits_for(denied, today)
    assert day_for(admin, admin.pk, today, now).user_id == admin.pk
    assert day_for(workload_supervisor, screener.pk, today, now).user_id == screener.pk
    with pytest.raises(PermissionDenied):
        policy_for(workload_supervisor)
    with pytest.raises(Http404):
        day_for(workload_supervisor, outsider.pk, today, now)
    with pytest.raises(Http404):
        assessment_for(workload_supervisor, 2**63)

    CapabilityEnd.objects.create(
        user=workload_supervisor, permission=supervision_grant, ends_at=now - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        assessment_for(workload_supervisor, screener.pk)
    group = Group.objects.create(name="Workload review group")
    group.permissions.add(supervision_grant)
    workload_supervisor.groups.add(group)
    assert assessment_for(workload_supervisor, screener.pk).user_id == screener.pk
    workload_supervisor.groups.remove(group)
    with pytest.raises(PermissionDenied):
        assessment_for(workload_supervisor, screener.pk)


def test_month_end_due_cutoff_and_unassessed_lists_share_active_screener_scope(
    settings, admin, workload_supervisor, screener, make_user
):
    settings.TIME_ZONE = "UTC"
    assert limits_for(workload_supervisor, date(2025, 2, 14), due=True).rows == ()
    assert limits_for(workload_supervisor, date(2025, 2, 14), unassessed=True).unassessed_count == 2
    jan31 = date(2025, 1, 31)
    setup_limit(admin, workload_supervisor, screener, months=1, assessed_on=jan31)
    disabled = make_user("disabled-screener", "cytotechnologist", is_active=False)
    stranger = make_user("other-role", "pathologist")
    screener.groups.add(admin.groups.get(name="admin"))
    before_due = limits_for(workload_supervisor, date(2025, 2, 13), due=True)
    at_due = limits_for(workload_supervisor, date(2025, 2, 14), due=True)
    overdue = limits_for(workload_supervisor, date(2025, 3, 1), due=True)
    assert before_due.rows == () and before_due.due_count == 0
    assert at_due.due_count == overdue.due_count == 1
    assert at_due.rows[0].user_id == screener.pk
    assert (at_due.rows[0].due_on, at_due.rows[0].due_label) == (date(2025, 2, 28), "Due in 14 d")
    assert overdue.rows[0].due_state == "overdue"
    unassessed = limits_for(workload_supervisor, date(2025, 3, 1), unassessed=True)
    assert unassessed.unassessed_count == 1
    assert [row.user_id for row in unassessed.rows] == [admin.pk]
    for other in (disabled, stranger):
        with pytest.raises(Http404):
            assessment_for(workload_supervisor, other.pk)


def test_long_configured_interval_and_history_for_former_screeners(
    settings, admin, workload_supervisor, screener
):
    settings.TIME_ZONE = "UTC"
    setup_limit(admin, workload_supervisor, screener, months=MONTHS_MAX, assessed_on=date(1, 1, 31))
    reading = limits_for(workload_supervisor, date(1, 1, 1), due=True)
    assert reading.due_count == 0 and reading.rows == ()
    (row,) = limits_for(workload_supervisor, date(2731, 8, 17), due=True).rows
    assert row.due_on == date(2731, 8, 31)

    screener.groups.clear()
    now = timezone.now()
    with pytest.raises(PermissionDenied):
        day_for(screener, screener.pk, laboratory_date(now), now)
    with pytest.raises(Http404):
        assessment_for(workload_supervisor, screener.pk)
    assert day_for(workload_supervisor, screener.pk, laboratory_date(now), now).assessments


def test_limit_reading_query_count_is_independent_of_the_number_of_accounts(
    admin, workload_supervisor, screener, make_user
):
    setup_limit(admin, workload_supervisor, screener)
    today = laboratory_date(timezone.now())
    with CaptureQueriesContext(connection) as fewer:
        assert len(limits_for(workload_supervisor, today).rows) == 2
    for number in range(39):
        make_user(f"another-screener-{number}", "cytotechnologist")
    with CaptureQueriesContext(connection) as more:
        assert len(limits_for(workload_supervisor, today).rows) == 41
    assert len(fewer) == len(more)
