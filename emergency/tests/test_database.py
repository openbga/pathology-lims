"""The database rules of emergency access (emergency migration 0002 and the models' constraints):
the history cannot be changed whatever path asks, and the rows themselves refuse what the services
refuse earlier. Each statement expected to fail runs in its own savepoint, so the test's transaction
survives. Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.utils import DatabaseError
from django.utils import timezone

from core.models import AccessCapacity, AccessKind, AccessRecord
from emergency.models import (
    EmergencyReview,
    EmergencySettings,
    EmergencyUse,
    EmergencyUseEnd,
)

from .conftest import REASONS

# What PostgreSQL raises for each rule, as Django maps it: the immutability trigger raises its own
# error, the others are check violations (an IntegrityError).
REFUSED = DatabaseError


def refused(error=REFUSED):
    return pytest.raises(error)


def run(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.rowcount


@pytest.fixture
def in_force(user_with_emergency, lab_settings, a_case, make_use):
    return make_use(user_with_emergency, a_case)


@pytest.fixture
def over(user_with_emergency, lab_settings, a_case, make_use):
    return make_use(user_with_emergency, a_case, over=True)


@pytest.fixture
def ended(user_with_emergency, lab_settings, a_case, make_use):
    use = make_use(user_with_emergency, a_case)
    EmergencyUseEnd.objects.create(use=use, ended_at=timezone.now())
    return use


def new_review(use, by, **changes):
    values = {
        "use": use,
        "reviewed_by": by,
        "reviewer_name": by.get_username(),
        "reviewer_username": by.get_username(),
        "reviewer_roles": "Administrator",
        "outcome": "appropriate",
        "note": "Asked the ward; the reason held.",
        "reviewed_at": timezone.now(),
    }
    values.update(changes)
    return EmergencyReview.objects.create(**values)


# History is never changed -----------------------------------------------------------------------


@pytest.fixture
def one_of_each(user_with_emergency, reviewer, lab_settings, a_case, make_use):
    """A use, its early end and a review of another use."""
    ended = make_use(user_with_emergency, a_case)
    ending = EmergencyUseEnd.objects.create(use=ended, ended_at=timezone.now())
    reviewed = make_use(user_with_emergency, a_case, over=True)
    return {
        "emergency_emergencyuse": ended,
        "emergency_emergencyuseend": ending,
        "emergency_emergencyreview": new_review(reviewed, reviewer),
    }


UPDATES = {
    "emergency_emergencyuse": "reason = 'Rewritten'",
    "emergency_emergencyuseend": "request_ref = 'rewritten'",
    "emergency_emergencyreview": "note = 'Rewritten'",
}
KEYS = {
    "emergency_emergencyuse": "id",
    "emergency_emergencyuseend": "use_id",
    "emergency_emergencyreview": "use_id",
}


@pytest.mark.parametrize("table", list(UPDATES))
def test_a_row_cannot_be_updated(one_of_each, table):
    row = one_of_each[table]
    with refused(), transaction.atomic():
        run(f"UPDATE {table} SET {UPDATES[table]} WHERE {KEYS[table]} = %s", [row.pk])


@pytest.mark.parametrize("table", list(UPDATES))
def test_a_row_cannot_be_deleted(one_of_each, table):
    row = one_of_each[table]
    with refused(), transaction.atomic():
        run(f"DELETE FROM {table} WHERE {KEYS[table]} = %s", [row.pk])
    with refused(), transaction.atomic():
        run(f"DELETE FROM {table}")


@pytest.mark.parametrize("table", list(UPDATES))
def test_a_changed_row_through_the_orm_is_refused_too(one_of_each, table):
    row = one_of_each[table]
    with refused(), transaction.atomic():
        row.save()
    with refused(), transaction.atomic():
        type(row).objects.filter(pk=row.pk).delete()
    with refused(), transaction.atomic():
        type(row).objects.filter(pk=row.pk).update(request_ref="rewritten")


def test_the_rows_are_still_there_after_the_refusals(one_of_each):
    for table, row in one_of_each.items():
        with refused(), transaction.atomic():
            run(
                f"UPDATE {table} SET request_ref = 'x'"
                if table != "emergency_emergencyreview"
                else f"UPDATE {table} SET note = 'x'"
            )
        assert type(row).objects.filter(pk=row.pk).exists()


def test_the_settings_may_change(lab_settings):
    # Only the three history tables are immutable: the settings are edited (with a revision).
    assert run("UPDATE emergency_emergencysettings SET minutes = 45") == 1
    assert EmergencySettings.objects.get().minutes == 45


# An early end -----------------------------------------------------------------------------------


def test_an_end_within_the_use_is_accepted(in_force):
    assert EmergencyUseEnd.objects.create(use=in_force, ended_at=timezone.now()).pk == in_force.pk


@pytest.mark.parametrize(
    "offset",
    [
        pytest.param(lambda use: use.started_at - timedelta(seconds=1), id="before-the-start"),
        pytest.param(lambda use: use.ends_at, id="at-the-time-limit"),
        pytest.param(lambda use: use.ends_at + timedelta(minutes=1), id="after-the-time-limit"),
    ],
)
def test_an_end_outside_the_use_is_refused(in_force, offset):
    with refused(IntegrityError), transaction.atomic():
        EmergencyUseEnd.objects.create(use=in_force, ended_at=offset(in_force))
    assert not EmergencyUseEnd.objects.exists()


def test_the_end_of_a_use_past_its_time_limit_is_refused(over):
    with refused(IntegrityError), transaction.atomic():
        EmergencyUseEnd.objects.create(use=over, ended_at=timezone.now())


def test_a_use_ends_once(ended):
    with refused(IntegrityError), transaction.atomic():
        EmergencyUseEnd.objects.create(use=ended, ended_at=timezone.now())
    assert EmergencyUseEnd.objects.count() == 1


# A review ---------------------------------------------------------------------------------------


def test_a_review_of_an_over_use_by_another_person_is_accepted(over, reviewer):
    assert new_review(over, reviewer).pk == over.pk


def test_a_review_of_a_use_the_person_ended_is_accepted(ended, reviewer):
    assert new_review(ended, reviewer).pk == ended.pk


def test_a_review_by_the_person_who_used_it_is_refused(over, user_with_emergency):
    with refused(IntegrityError), transaction.atomic():
        new_review(over, user_with_emergency)
    assert not EmergencyReview.objects.exists()


def test_a_review_of_an_ended_use_by_the_person_who_used_it_is_refused(ended, user_with_emergency):
    with refused(IntegrityError), transaction.atomic():
        new_review(ended, user_with_emergency)


def test_a_review_of_a_use_still_in_force_is_refused(in_force, reviewer):
    with refused(IntegrityError), transaction.atomic():
        new_review(in_force, reviewer)
    assert not EmergencyReview.objects.exists()


def test_a_use_is_reviewed_once(over, reviewer, make_user):
    new_review(over, reviewer)
    with refused(IntegrityError), transaction.atomic():
        new_review(over, make_user("lab-admin-two", "admin"))
    assert EmergencyReview.objects.count() == 1


@pytest.mark.parametrize(
    "changes",
    [{"outcome": "fine"}, {"outcome": ""}, {"note": ""}],
    ids=["outcome-unknown", "outcome-empty", "note-empty"],
)
def test_a_review_needs_an_outcome_and_a_note(over, reviewer, changes):
    with refused(IntegrityError), transaction.atomic():
        new_review(over, reviewer, **changes)


# A use ------------------------------------------------------------------------------------------


def test_a_use_is_checked_by_the_database(user_with_emergency, lab_settings, a_case, make_use):
    now = timezone.now()
    cases = [
        {"reason": ""},
        {"explanation": ""},
        {"minutes": 4},
        {"minutes": 481},
        {"started_at": now, "ends_at": now},
        {"started_at": now, "ends_at": now - timedelta(minutes=1)},
    ]
    for changes in cases:
        with refused(IntegrityError), transaction.atomic():
            make_use(user_with_emergency, a_case, **changes)
    assert not EmergencyUse.objects.exists()
    assert make_use(user_with_emergency, a_case, minutes=5).minutes == 5
    assert make_use(user_with_emergency, a_case, minutes=480).minutes == 480


# An access record -------------------------------------------------------------------------------


def record(account, *, capacity, emergency_use_id=None):
    return AccessRecord.objects.create(
        account=account,
        capacity=capacity,
        kind=AccessKind.REVEALED,
        object_type="patients.patient",
        object_id="1",
        emergency_use_id=emergency_use_id,
    )


def test_an_emergency_record_is_a_staff_record(user_with_emergency, make_user, clinic, in_force):
    marked = record(
        user_with_emergency, capacity=AccessCapacity.LABORATORY, emergency_use_id=in_force.pk
    )
    assert marked.emergency_use_id == in_force.pk
    portal = make_user("portal", client=clinic)
    with refused(IntegrityError) as caught, transaction.atomic():
        record(portal, capacity=AccessCapacity.CLIENT, emergency_use_id=in_force.pk)
    assert "access_record_emergency_staff" in str(caught.value)
    # A client record that is not marked with a use is as it always was.
    assert record(portal, capacity=AccessCapacity.CLIENT).emergency_use_id is None


def test_the_same_rule_holds_for_raw_sql(user_with_emergency, in_force):
    with refused(IntegrityError), transaction.atomic():
        run(
            "INSERT INTO core_accessrecord (occurred_at, account_id, capacity, kind, object_type,"
            " object_id, request_ref, emergency_use_id) "
            "VALUES (now(), %s, 'client', 'revealed', 'patients.patient', '1', '', %s)",
            [user_with_emergency.pk, in_force.pk],
        )


# The settings -----------------------------------------------------------------------------------


def test_the_settings_are_one_row(db):
    with refused(IntegrityError) as caught, transaction.atomic():
        EmergencySettings.objects.create(pk=2, minutes=30, notify_roles=["admin"], reasons=REASONS)
    assert "emergency_settings_single" in str(caught.value)
    assert not EmergencySettings.objects.exists()
    assert EmergencySettings.objects.create(pk=1).minutes is None


@pytest.mark.parametrize("minutes", [0, 4, 481, 1000])
def test_the_time_limit_is_within_its_bounds(db, minutes):
    with refused(IntegrityError) as caught, transaction.atomic():
        EmergencySettings.objects.create(pk=1, minutes=minutes)
    assert "emergency_settings_minutes" in str(caught.value)


@pytest.mark.parametrize("minutes", [5, 30, 480, None])
def test_a_time_limit_within_its_bounds_or_none(db, minutes):
    assert EmergencySettings.objects.create(pk=1, minutes=minutes).minutes == minutes


def test_the_time_limit_of_a_saved_row_is_checked_too(lab_settings):
    for minutes in (4, 481):
        with refused(IntegrityError), transaction.atomic():
            run("UPDATE emergency_emergencysettings SET minutes = %s", [minutes])
    assert EmergencySettings.objects.get().minutes == 30
