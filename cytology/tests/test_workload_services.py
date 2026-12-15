"""Workload decisions and the count shared by the two screening routes."""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from core.models import AuditEvent
from cytology import workload
from cytology.models import (
    GynecologyScreen,
    GynecologyScreenSlide,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from cytology.permissions import can_record_workload, can_rescreen
from cytology.workload import declare_day
from histology.tests.conftest import he as he
from reports.tests.gynecology_helpers import supervise

from . import primary_helpers as primary
from .rescreen_helpers import authorize
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import screen
from .test_primary import marked as marked
from .test_primary import offered as offered
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, state, today
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def test_activation_carries_prior_work_and_rolls_back_an_entire_roster(
    admin, reviewer, screener, checked_direct, cyto_case, marked, offered
):
    first = screen(screener, cyto_case)
    original = state(screener)
    assert original.pop("slide_count") == 1 and set(original.values()) == {None}
    setup = policy(admin, 6)
    with pytest.raises(ValidationError) as error:
        primary.screen(screener, marked, *offered)
    assert error.value.code == "workload_unassessed"
    assessment = assess(reviewer, screener, 6)
    note = declare(screener, None, note="Example circumstance.")
    with pytest.raises(ValidationError) as error:
        primary.screen(screener, marked, *offered)
    assert error.value.code == "workload_hours"
    short = declare(screener, "3.99", expected_revision=1, reason="Recorded hours.")
    with pytest.raises(ValidationError) as error:
        primary.screen(screener, marked, *offered)
    assert error.value.code == "workload_exceeded"
    assert not GynecologyScreen.objects.exists() and not GynecologyScreenSlide.objects.exists()
    full = declare(screener, "4", expected_revision=2, reason="Updated hours.")
    accepted = primary.screen(screener, marked, *offered)
    assert accepted.slides.count() == 2
    assert state(screener) == dict(
        slide_count=3,
        maximum=6,
        review_months=9,
        zone=setup.zone,
        personal_limit=6,
        assessed_on=assessment.assessed_on,
        hours=Decimal("4"),
        allowance=3,
    )
    assert state(screener, first.recorded_at)["maximum"] is None
    assert state(screener, setup.recorded_at)["personal_limit"] is None
    assert state(screener, note.recorded_at)["hours"] is None
    assert state(screener, short.recorded_at)["allowance"] == 2
    assert state(screener, full.recorded_at)["slide_count"] == 1


def test_every_revision_has_a_private_reason_and_one_matching_audit(admin, reviewer, screener):
    day = declare(screener, None, note="  Example day note. ")
    assert day.hours is None and day.note == "Example day note."
    earlier = today() - timedelta(days=3)
    first = policy(admin)
    assessment = assess(reviewer, screener, assessed_on=earlier)
    reason = "Correct the example."
    second = policy(admin, 9, expected_revision=1, reason=reason)
    later = assess(reviewer, screener, expected_revision=1, reason=reason)
    hours = declare(screener, "0", expected_revision=1, reason=reason)
    assert later.assessed_on == today() and later.limit == assessment.limit
    assert state(screener)["allowance"] == 0
    for previous, current, actor in (
        (first, second, admin),
        (assessment, later, reviewer),
        (day, hours, screener),
    ):
        assert current.previous == previous and current.sequence == 2
        assert current.reason == reason and previous.reason == ""
        assert current.recorded_at >= previous.recorded_at
        for row in (previous, current):
            event = row.audit_event
            assert event.actor == row.recorded_by == actor
            assert event.object_type == event.action == row._meta.label_lower
            assert event.object_id == str(row.pk) and event.occurred_at <= row.recorded_at
            assert event.before == {} and event.reason == ""
            assert event.after == {"previous": row.previous_id, "sequence": row.sequence}
    assert AuditEvent.objects.filter(object_type__startswith="cytology.workload").count() == 6


def test_role_without_capability_and_grant_without_role_are_insufficient(
    admin, supervisor, reviewer, screener, clinic, make_user
):
    portal = make_user("workload-portal", client=clinic)
    owner = make_user("workload-owner", is_superuser=True)
    for account in (supervisor, reviewer, portal, owner, None):
        with pytest.raises(PermissionDenied):
            policy(account)
        with pytest.raises(PermissionDenied):
            declare(account)
    with pytest.raises(ValidationError, match="administrator"):
        assess(reviewer, screener)
    policy(admin)
    for account in (admin, supervisor, screener, supervise(owner), supervise(portal), None):
        with pytest.raises(PermissionDenied):
            assess(account, screener)
    for subject in (portal, owner, supervisor, reviewer):
        with pytest.raises(ValidationError, match="active screener"):
            assess(reviewer, subject)
    permission = reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=reviewer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        assess(reviewer, screener)
    reviewer.groups.get().permissions.add(permission)
    assert assess(reviewer, admin).user_id == admin.pk
    assert declare(admin).user_id == admin.pk
    User.objects.filter(pk=screener.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active screener"):
        assess(reviewer, screener)
    with pytest.raises(PermissionDenied):
        declare(screener)


@pytest.mark.django_db(transaction=True)
def test_rescreen_grant_end_applies_from_the_next_workload_transaction(
    admin, reviewer, make_user, screener
):
    policy(admin)
    person = authorize(make_user("rescreener", "client_services"))
    grant = person.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    with transaction.atomic(), connection.cursor() as cursor:
        # Put the end between transaction start and both inserts without a timed wait.
        cursor.execute("SELECT transaction_timestamp() + interval '1 microsecond'")
        (end,) = cursor.fetchone()
        CapabilityEnd.objects.create(user=person, permission=grant, ends_at=end)
        assert can_rescreen(person)
        day = declare(person)
        limit = assess(reviewer, person)
        assert end < day.recorded_at <= limit.recorded_at

    assert not can_record_workload(person)
    change = dict(expected_revision=1, reason="Updated example.")
    with pytest.raises(PermissionDenied):
        declare(person, "4", day=day.day, **change)
    with pytest.raises(ValidationError, match="active screener"):
        assess(reviewer, person, 4, **change)
    assert WorkloadDay.objects.get() == day
    assert WorkloadLimit.objects.get() == limit
    events = AuditEvent.objects.filter(
        action__in=("cytology.workloadday", "cytology.workloadlimit")
    )
    assert set(events.values_list("pk", "actor_id")) == {
        (day.audit_event_id, person.pk),
        (limit.audit_event_id, reviewer.pk),
    }

    person.groups.add(screener.groups.get())
    assert not can_rescreen(person)
    assert declare(person, "4", day=day.day, **change).previous == day
    assert assess(reviewer, person, 4, **change).previous == limit


def test_whole_settings_positive_limits_and_assessment_order(admin, reviewer, screener):
    for invalid in (None, True, 0, -1, "2", Decimal("2"), 2**31):
        with pytest.raises(ValidationError):
            policy(admin, invalid)
        with pytest.raises(ValidationError):
            policy(admin, review_months=invalid)
    policy(admin, 65)
    for invalid in (None, True, 0, 66, -1, "2", Decimal("2")):
        with pytest.raises(ValidationError):
            assess(reviewer, screener, invalid)
    for day in (None, today() + timedelta(days=1), timezone.now()):
        with pytest.raises(ValidationError):
            assess(reviewer, screener, assessed_on=day)
    assess(reviewer, screener, 65)
    with pytest.raises(ValidationError):
        assess(
            reviewer,
            screener,
            60,
            assessed_on=today() - timedelta(days=1),
            expected_revision=1,
            reason="Out of order.",
        )
    declare(screener, "4")
    assert state(screener)["allowance"] == 32
    assess(reviewer, screener, 61, expected_revision=1, reason="Same-day correction.")
    assert state(screener)["allowance"] == 30
    policy(admin, 20, expected_revision=1, reason="Lower maximum.")
    assert state(screener)["allowance"] == 10
    declare(screener, "10.5", expected_revision=1, reason="Longer day.")
    assert state(screener)["allowance"] == 20


def test_every_stream_rejects_stale_unchanged_and_unexplained_revisions(admin, reviewer, screener):
    policy(admin)
    assess(reviewer, screener)
    declare(screener)
    for append, change in (
        (partial(policy, admin), {"maximum": 11}),
        (partial(assess, reviewer, screener), {"limit": 4}),
        (partial(declare, screener), {"hours": "0"}),
    ):
        with pytest.raises(ValidationError) as error:
            append(expected_revision=1, reason="Same.")
        assert error.value.code == "unchanged"
        for revision in (0, 2, True, "1", None):
            with pytest.raises(ValidationError) as error:
                append(expected_revision=revision, reason="Changed.", **change)
            assert error.value.code == "stale"
        for reason in ("", "  ", "\x00", "X" * 1001):
            with pytest.raises(ValidationError) as error:
                append(expected_revision=1, reason=reason, **change)
            assert "reason" in error.value.message_dict
    assert (
        WorkloadPolicy.objects.count()
        == WorkloadLimit.objects.count()
        == WorkloadDay.objects.count()
        == 1
    )


def test_only_finite_decimal_hours_through_the_actual_local_day(screener, settings):
    settings.TIME_ZONE = "America/New_York"
    short = date(2024, 3, 10)
    long = date(2024, 11, 3)
    for hours in (
        "1",
        1,
        1.0,
        True,
        Decimal("-0.01"),
        Decimal("1.001"),
        Decimal("1.000"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("23.01"),
    ):
        with pytest.raises(ValidationError):
            declare_day(actor=screener, day=short, hours=hours, expected_revision=0)
    for note in ("", " ", "X" * 1001, "\x00"):
        with pytest.raises(ValidationError):
            declare(screener, None, note=note)
    with pytest.raises(ValidationError):
        declare(screener, day=today() + timedelta(days=1))
    assert declare(screener, "23.00", day=short).hours == 23
    assert declare(screener, "25", day=long).hours == 25
    settings.TIME_ZONE = "Pacific/Apia"
    with pytest.raises(ValidationError, match="exists"):
        declare(screener, "0", day=date(2011, 12, 30))


def test_notes_corrections_and_voids_do_not_restore_capacity_or_repeat_work(
    admin, reviewer, screener, checked_direct, cyto_case, marked, offered, supervisor
):
    first = screen(screener, cyto_case)
    second = primary.screen(screener, marked, *offered)
    policy(admin, 3)
    assess(reviewer, screener, 3)
    declare(screener, "0")
    reason = "Example correction."
    screen(screener, cyto_case, action="correct", reason=reason, notes="Later note.")
    alternate = primary.choices(supervisor, suffix="B")
    primary.screen(screener, marked, *alternate, action="correct", reason=reason)
    screen(screener, cyto_case, action="void", reason=reason)
    primary.screen(screener, marked, action="void", reason=reason)
    for record in (first, second):
        assert record.slides.exists()
    assert state(screener)["slide_count"] == 3
    declare(screener, "8", expected_revision=1, reason="Changed hours.")
    with pytest.raises(ValidationError) as error:
        screen(screener, cyto_case, reason="Another review.")
    assert error.value.code == "workload_exceeded"
    policy(admin, 6, expected_revision=1, reason="New maximum.")
    assess(reviewer, screener, 6, expected_revision=1, reason="New assessment.")
    screen(screener, cyto_case, reason="Another review.")
    primary.screen(screener, marked, *alternate, reason="Another review.")
    assert state(screener)["slide_count"] == 6


def test_days_and_policy_do_not_silently_change_time_zone(
    admin, screener, settings, cyto_case, checked_direct
):
    settings.TIME_ZONE = "Etc/UTC"
    declare(screener)
    settings.TIME_ZONE = "America/New_York"
    with pytest.raises(ValidationError, match="time zone"):
        policy(admin)
    assert not WorkloadPolicy.objects.exists()
    settings.TIME_ZONE = "Etc/UTC"
    policy(admin)
    settings.TIME_ZONE = "America/New_York"
    with pytest.raises(ValidationError, match="time zone"):
        screen(screener, cyto_case)


def test_an_audit_failure_rolls_back_even_the_first_policy(monkeypatch, admin):
    original = workload.record_event

    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError("Audit failure.")

    monkeypatch.setattr(workload, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failure"):
        policy(admin)
    assert not WorkloadPolicy.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.workloadpolicy").exists()
