"""Workload examples on the same database clock as the recording services."""

from decimal import Decimal

import pytest
from django.db import connection

from cases.days import laboratory_date
from cytology.workload import assess_limit, declare_day, save_policy
from reports.tests.gynecology_helpers import supervise


@pytest.fixture
def admin(make_user):
    return make_user("workload-admin", "admin")


@pytest.fixture
def reviewer(billing):
    return supervise(billing)


def today():
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return laboratory_date(cursor.fetchone()[0])


def policy(actor, maximum=10, **changes):
    values = dict(actor=actor, maximum=maximum, review_months=9, expected_revision=0)
    return save_policy(**(values | changes))


def assess(actor, user, limit=5, **changes):
    values = dict(
        actor=actor, user_id=user.pk, limit=limit, assessed_on=today(), expected_revision=0
    )
    return assess_limit(**(values | changes))


def declare(actor, hours="8", **changes):
    values = dict(
        actor=actor,
        day=today(),
        hours=Decimal(hours) if hours is not None else None,
        expected_revision=0,
    )
    return declare_day(**(values | changes))


def state(user, at=None):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT * FROM cytology_workload_state(%s, coalesce(%s, statement_timestamp()))",
            [user.pk, at],
        )
        return dict(
            zip((column.name for column in cursor.description), cursor.fetchone(), strict=True)
        )
