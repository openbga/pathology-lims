"""Lifecycle and migration preflight invariants. No patient reveal is requested."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction

from emergency import services
from emergency.tests.conftest import shown


def test_end_at_the_time_limit_returns_the_ordinary_expiry_message(
    user_with_emergency, make_use, a_case
):
    # Model an expiry during this transaction. Both instants come from PostgreSQL.
    with connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp(), statement_timestamp()")
        began, now = cursor.fetchone()
    assert now > began
    deadline = began + (now - began) / 2
    use = make_use(
        user_with_emergency, a_case, started_at=deadline - timedelta(minutes=30), ends_at=deadline
    )
    with pytest.raises(ValidationError, match="already ended"):
        services.end(actor=user_with_emergency, use_id=use.pk)


def test_a_review_is_dated_at_or_after_the_end_it_reviews(
    user_with_emergency, reviewer, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    ended = services.end(actor=user_with_emergency, use_id=use.pk)
    review = services.record_review(
        actor=reviewer,
        use_id=use.pk,
        outcome="appropriate",
        note="Checked the synthetic exercise.",
        shown=shown(use, reviewer),
    )
    assert review.reviewed_at >= ended.ended_at


@pytest.mark.django_db(transaction=True)
def test_overlapping_end_and_review_preserve_chronology(
    user_with_emergency, reviewer, a_case, make_use
):
    from django.db import connections

    use = make_use(user_with_emergency, a_case)

    def finish():
        try:
            return services.end(actor=user_with_emergency, use_id=use.pk).ended_at
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT transaction_timestamp()")
            request_began = cursor.fetchone()[0]
        ended_at = executor.submit(finish).result(timeout=20)
        review = services.record_review(
            actor=reviewer,
            use_id=use.pk,
            outcome="appropriate",
            note="The simulated exercise was reviewed after it ended.",
            shown=shown(use, reviewer),
        )
    assert request_began < ended_at
    assert ended_at <= review.reviewed_at


GUARDS = [
    "core.migrations.0005_access_record_emergency_use",
    "emergency.migrations.0001_initial",
    "emergency.migrations.0002_database_rules",
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("migration", GUARDS)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_reverse_preflight_requires_a_fresh_reading(migration, level):
    # Exercise only the standalone preflight, on empty tables. No DDL is run.
    guard = import_module(migration).Migration.operations[-1].reverse_sql
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        with pytest.raises(DatabaseError, match="(?i)read committed"), transaction.atomic():
            cursor.execute(guard)
