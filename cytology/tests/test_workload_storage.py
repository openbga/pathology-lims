"""Separate PostgreSQL checks from service and form validation."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models.expressions import RawSQL
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import day_start
from cases.tests.test_correction_services import cancel
from core.models import AuditEvent
from cytology.models import (
    GynecologyScreen,
    GynecologyScreenSlide,
    Screening,
    ScreeningSlide,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import cut, done

from .screen_helpers import block, details, direct, screen
from .screen_helpers import checked_direct as checked_direct
from .test_primary import marked as marked
from .test_primary import offered as offered
from .test_primary_storage import fields
from .test_screen_storage import direct_values
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, state, today
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def insert(model, actor, values, *, audit=None):
    """Submit a matching event even for rejected changes to isolate the row checks."""
    values = {"sequence": 1, "zone": settings.TIME_ZONE, "recorded_by": actor} | values
    key = 100000 + values["sequence"]
    event = dict(
        object_type=model._meta.label_lower,
        object_id=str(key),
        action=model._meta.label_lower,
        actor=actor,
        after={"sequence": values["sequence"], "previous": values.get("previous_id")},
    )
    return model.objects.create(
        id=key, audit_event=AuditEvent.objects.create(**(event | (audit or {}))), **values
    )


def refused(model, actor, values, *, audit=None, rule="cytology_workload_valid"):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        insert(model, actor, values, audit=audit)
    assert error.value.__cause__.diag.constraint_name == rule


def test_raw_policy_needs_a_fresh_exact_audit_and_ordered_attribution(admin, screener):
    initial = {"maximum": 50, "review_months": 6}
    refused(WorkloadPolicy, screener, initial)
    for change in (
        {"maximum": 0},
        {"review_months": 0},
        {"sequence": 2},
        {"recorded_at": timezone.now() - timedelta(days=1)},
    ):
        refused(WorkloadPolicy, admin, initial | change)
    for audit in (
        {"actor": screener},
        {"action": "other"},
        {"object_type": "other"},
        {"object_id": "0"},
        {"reason": "Private reason."},
        {"before": {"x": 0}},
        {"after": {"sequence": 1, "previous": None, "note": "Private note."}},
    ):
        refused(WorkloadPolicy, admin, initial, audit=audit, rule="cytology_workload_audited")
    first = insert(WorkloadPolicy, admin, initial)
    changed = initial | {
        "maximum": 20,
        "previous_id": first.pk,
        "sequence": 2,
        "reason": "Corrected limit.",
    }
    for change in ({"previous_id": None}, {"maximum": 50}, {"sequence": 3}, {"reason": "  "}):
        refused(WorkloadPolicy, admin, changed | change)
    assert insert(WorkloadPolicy, admin, changed).previous == first


def test_raw_limits_require_a_current_grant_and_ordered_dates(
    admin, supervisor, reviewer, screener, pathologist
):
    values = {"user": screener, "limit": 4, "assessed_on": today()}
    refused(WorkloadLimit, reviewer, values)
    policy(admin)
    for denied in (admin, supervisor, pathologist, screener):
        refused(WorkloadLimit, denied, values)
    for change in (
        {"user": pathologist},
        {"limit": 0},
        {"limit": 11},
        {"assessed_on": today() + timedelta(days=1)},
    ):
        refused(WorkloadLimit, reviewer, values | change)
    permission = reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=reviewer, permission=permission, ends_at=timezone.now() - timedelta(days=2)
    )
    refused(WorkloadLimit, reviewer, values)
    reviewer.groups.get().permissions.add(permission)
    first = insert(WorkloadLimit, reviewer, values)
    update = values | {"previous_id": first.pk, "sequence": 2, "reason": "Reassessed."}
    refused(WorkloadLimit, reviewer, update)
    refused(WorkloadLimit, reviewer, update | {"assessed_on": today() - timedelta(days=1)})
    assert insert(WorkloadLimit, reviewer, update | {"limit": 3}).previous == first


@pytest.mark.parametrize(
    ("zone", "day", "start"),
    [
        ("America/St_Johns", date(2008, 11, 1), "2008-11-01T02:30Z"),
        ("America/St_Johns", date(2008, 11, 2), "2008-11-02T02:30Z"),
        ("America/St_Johns", date(2008, 11, 3), "2008-11-03T03:30Z"),
        ("America/Havana", date(2020, 11, 1), "2020-11-01T04:00Z"),
        ("America/Toronto", date(1919, 3, 31), "1919-03-31T04:30Z"),
        ("Africa/Monrovia", date(1972, 1, 7), "1972-01-07T00:44:30Z"),
        ("Pacific/Apia", date(2011, 12, 30), "2011-12-30T10:00Z"),
        ("US/Eastern", date(2024, 3, 11), "2024-03-11T04:00Z"),
    ],
)
def test_workload_start_matches_first_laboratory_instant(settings, zone, day, start):
    settings.TIME_ZONE = zone
    with connection.cursor() as cursor:
        cursor.execute("SELECT cytology_workload_start(%s, %s)", [day, zone])
        assert cursor.fetchone()[0] == day_start(day) == datetime.fromisoformat(start)


@pytest.mark.parametrize(
    ("day", "maximum"),
    [(date(2008, 11, 1), Decimal("24.00")), (date(2008, 11, 2), Decimal("25.00"))],
)
def test_hours_when_clocks_return_to_the_preceding_date(settings, screener, day, maximum):
    settings.TIME_ZONE = "America/St_Johns"
    excess = maximum + Decimal("0.01")
    with pytest.raises(ValidationError, match="length of the day"):
        declare(screener, excess, day=day)
    refused(WorkloadDay, screener, {"user": screener, "day": day, "hours": excess})
    assert declare(screener, maximum, day=day).hours == maximum


def test_raw_hours_do_not_round_or_accept_skipped_dates_or_another_author(
    settings, admin, reviewer, screener
):
    settings.TIME_ZONE = "America/New_York"
    values = {"user": screener, "day": date(2024, 3, 10), "hours": Decimal("23")}
    refused(WorkloadDay, admin, values)
    refused(WorkloadDay, reviewer, values)
    for number in ("-0.01", "23.01", "1.005", "1.000", "NaN", "Infinity"):
        refused(WorkloadDay, screener, values | {"hours": RawSQL("%s::numeric", [number])})
    for change in (
        {"day": today() + timedelta(days=1)},
        {"hours": None},
        {"note": " "},
        {"zone": "Pacific/Apia", "day": date(2011, 12, 30), "hours": 0},
    ):
        refused(WorkloadDay, screener, values | change)
    first = insert(WorkloadDay, screener, values)
    update = values | {"sequence": 2, "previous_id": first.pk, "reason": "Example change."}
    refused(WorkloadDay, screener, update)
    refused(WorkloadDay, screener, update | {"hours": 3, "day": date(2024, 11, 3)})
    assert insert(WorkloadDay, screener, update | {"hours": None}).hours is None


def test_all_three_histories_cannot_be_rewritten_or_erased(admin, reviewer, screener):
    for row in (policy(admin), assess(reviewer, screener), declare(screener)):
        table = row._meta.db_table
        for query in (f"UPDATE {table} SET reason = 'Revised'", f"DELETE FROM {table}"):
            with (
                pytest.raises(DatabaseError, match="Historical records"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(query)
        assert type(row).objects.get() == row


def test_raw_captures_on_both_routes_share_the_final_check(
    admin, reviewer, screener, cyto_case, checked_direct, marked, offered
):
    direct_row = direct_values(screener, cyto_case, checked_direct)
    primary_row = fields(screener, marked, offered)
    policy(admin, 2)
    for stage in ("unassessed", "hours", "exceeded"):
        if stage == "hours":
            assess(reviewer, screener, 2)
        elif stage == "exceeded":
            declare(screener, "0")
        for model, values in ((Screening, direct_row), (GynecologyScreen, primary_row)):
            with pytest.raises(IntegrityError) as error, transaction.atomic():
                model.objects.create(**values)
            assert error.value.__cause__.diag.constraint_name == f"cytology_workload_{stage}"
    assert not ScreeningSlide.objects.exists() and not GynecologyScreenSlide.objects.exists()
    assert not Screening.objects.exists() and not GynecologyScreen.objects.exists()


def test_raw_batch_last_check_sees_all_the_captured_slides(
    admin, reviewer, screener, cyto_case, cyto_parts, checked_direct, he, histotechnologist
):
    other = direct(screener, cyto_parts[0], he)
    done(histotechnologist, cyto_case, other)
    other.refresh_from_db()
    policy(admin, 1)
    assess(reviewer, screener, 1)
    declare(screener)
    records = [
        Screening(**direct_values(screener, cyto_case, item)) for item in (checked_direct, other)
    ]
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        Screening.objects.bulk_create(records)
    assert error.value.__cause__.diag.constraint_name == "cytology_workload_exceeded"
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()


def test_old_block_roster_remains_counted_after_changes_and_cancellation(
    screener, cyto_case, cyto_parts, accessioner, histotechnologist, he
):
    details(screener, cyto_parts[0])
    cell = block(screener, cyto_parts[0])
    slides = cut(histotechnologist, cyto_case, cell, count=2)
    done(histotechnologist, cyto_case, *slides)
    first = screen(screener, cyto_case, "A1")
    extra = cut(histotechnologist, cyto_case, cell)[0]
    done(histotechnologist, cyto_case, extra)
    assert state(screener)["slide_count"] == 2
    second = screen(screener, cyto_case, "A1", reason="New work.")
    cancel(accessioner, cyto_case)
    assert state(screener)["slide_count"] == 5
    assert state(screener, first.recorded_at)["slide_count"] == 2
    assert state(screener, first.recorded_at + timedelta(hours=24))["slide_count"] == 3
    assert state(screener, second.recorded_at + timedelta(hours=24))["slide_count"] == 0


def test_one_statement_cannot_split_a_roster_across_the_two_routes(
    admin, reviewer, screener, cyto_case, checked_direct, marked, offered
):
    # Each append would fit by itself. Both have exactly the same instant.
    policy(admin, 2)
    assess(reviewer, screener, 2)
    declare(screener)
    direct_row = direct_values(screener, cyto_case, checked_direct)
    primary_row = fields(screener, marked, offered)
    with (
        pytest.raises(IntegrityError) as error,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            """
            WITH first AS (
                INSERT INTO cytology_screening (
                    case_id, case_revision, patient_id, move_sequence, part_id, part_revision,
                    part_record_id, slide_id, preparation_revision, number, action, notes,
                    reason, recorded_by_id, recorder
                ) VALUES (
                    %(case_id)s, %(case_revision)s, %(patient_id)s, %(move_sequence)s,
                    %(part_id)s, %(part_revision)s, %(part_record_id)s, %(slide_id)s,
                    %(preparation_revision)s, 1, 'screen', '', '', %(user_id)s, %(recorder)s
                ) RETURNING recorded_by_id, recorder
            )
            INSERT INTO cytology_gynecologyscreen (
                case_id, case_revision, patient_id, move_sequence, merge_sequence, history_id,
                hold_sequence, material_sequence, number, action, interpretation_id, adequacies,
                reason, recorded_by_id, recorder
            )
            SELECT %(g_case_id)s, %(g_case_revision)s, %(g_patient_id)s, %(g_move_sequence)s,
                   %(g_merge_sequence)s, %(g_history_id)s, %(g_hold_sequence)s,
                   %(g_material_sequence)s, 1, 'screen', %(g_interpretation_id)s,
                   %(selections)s::jsonb, '', recorded_by_id, recorder
            FROM first
            """,
            direct_row
            | {f"g_{field}": value for field, value in primary_row.items()}
            | {"user_id": screener.pk, "selections": json.dumps(primary_row["adequacies"])},
        )
    assert error.value.__cause__.diag.constraint_name == "cytology_workload_exceeded"
    assert not Screening.objects.exists() and not GynecologyScreen.objects.exists()
    assert state(screener)["slide_count"] == 0
