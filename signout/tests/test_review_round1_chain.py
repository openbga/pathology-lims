"""PostgreSQL enforces one successor even when two ordinary inserts have the same predecessor."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import DatabaseError, connection, connections, transaction

from signout.models import Assignment
from signout.services import take_case

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("level", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("pair", ["two first", "two replacements", "assign and take"])
def test_concurrent_database_inserts_leave_one_chain(
    level, pair, case, supervisor, pathologist, pathologist_two, make_user
):
    previous = None
    if pair == "two replacements":
        first_reviewer = make_user("review-initial-assignee", "pathologist")
        previous = take_case(actor=first_reviewer, case_id=case.pk, seen=None)
    start = Barrier(2)

    def add(assignee, actor):
        try:
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
                        cursor.execute("SET LOCAL statement_timeout = '15s'")
                    # Both connections have observed the original chain before either appends.
                    assert Assignment.objects.filter(case_id=case.pk).count() == int(
                        previous is not None
                    )
                    start.wait(timeout=15)
                    row = Assignment.objects.create(
                        case_id=case.pk,
                        sequence=2 if previous else 1,
                        pathologist_id=assignee.pk,
                        assigned_by_id=actor.pk,
                        replaces_id=previous.pk if previous else None,
                        reason="Weekend cover." if previous else "",
                    )
                return row.pk, None
            except DatabaseError as exc:
                return None, getattr(exc.__cause__, "sqlstate", None)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        submitted = [
            workers.submit(add, pathologist, supervisor),
            workers.submit(
                add, pathologist_two, pathologist_two if pair == "assign and take" else supervisor
            ),
        ]
        outcomes = [future.result(timeout=30) for future in submitted]
    winners = [pk for pk, _ in outcomes if pk is not None]
    refusals = [state for pk, state in outcomes if pk is None]
    assert len(winners) == len(refusals) == 1
    # A conflicting unique key or a serialization failure can refuse the concurrent append.
    assert refusals[0] in {"23505", "40001"}
    chain = list(Assignment.objects.filter(case=case).order_by("sequence"))
    assert [row.pk for row in chain] == ([previous.pk] if previous else []) + winners
    assert chain[-1].replaces_id == (previous.pk if previous else None)
    assert Assignment.objects.get(case=case, replaced_by__isnull=True).pk == winners[0]
