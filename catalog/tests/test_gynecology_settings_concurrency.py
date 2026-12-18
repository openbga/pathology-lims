"""Competing catalog writes and decisions share the same PostgreSQL locks."""

from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from threading import Barrier
from time import monotonic, sleep

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from catalog import gynecology
from catalog.models import GynecologyAuthority
from core.models import AuditEvent

from .test_gynecology_settings import create, decide, edit
from .test_gynecology_settings import subject as subject

pytestmark = pytest.mark.django_db(transaction=True)


def race(one, two):
    start = Barrier(2)

    def worker(action):
        try:
            start.wait(timeout=10)
            return action()
        except ValidationError as error:
            assert "changed" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, action) for action in (one, two)]
        return [future.result(timeout=20) for future in futures]


def test_racing_first_grants_and_withdrawals_append_exactly_once(keeper, subject, make_user):
    other = make_user("other-keeper", "admin")
    for sequence, granted in ((0, True), (1, False)):
        results = race(
            partial(decide, keeper, subject, sequence, granted),
            partial(decide, other, subject, sequence, granted),
        )
        assert results.count(None) == 1
        head = gynecology.authority_for(subject.pk)
        assert head in results and head.sequence == sequence + 1 and head.granted == granted
        assert GynecologyAuthority.objects.count() == head.sequence
        assert (
            AuditEvent.objects.filter(object_type=head._meta.label_lower).count() == head.sequence
        )


def test_two_keepers_can_grant_each_other_without_locking_in_opposite_orders(make_user):
    one, two = [make_user(name, "supervisor", "cytotechnologist") for name in ("one", "two")]
    grants = race(lambda: decide(one, two), lambda: decide(two, one))
    assert [(row.created_by, row.user) for row in grants] == [(one, two), (two, one)]


def test_racing_choice_edits_cannot_both_write_the_same_revision(keeper, make_user):
    choice = create(keeper)
    other = make_user("other-keeper", "admin")
    results = race(
        lambda: edit(keeper, choice, is_negative=True),
        lambda: edit(other, choice, is_active=False),
    )
    assert results.count(None) == 1
    choice.refresh_from_db()
    assert choice.revision == choice.revisions.count() == 2
    assert choice.is_active == choice.is_negative
    assert AuditEvent.objects.filter(object_type=choice._meta.label_lower).count() == 2


def after_wait(first, waiting):
    """Commit the first operation only after PostgreSQL confirms the second is blocked."""
    pid = Future()

    def worker():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.set_result(cursor.fetchone()[0])
                return waiting()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            first()
            pending = pool.submit(worker)
            blocked = pid.result(timeout=10)
            deadline = monotonic() + 10
            while True:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [blocked])
                if cursor.fetchone()[0]:
                    break
                assert not pending.done() and monotonic() < deadline
                sleep(0.01)
        return pending.result(timeout=10)


def test_a_held_authority_read_blocks_even_a_first_grant_and_rechecks_withdrawals(keeper, subject):
    def hold():
        return gynecology.authority_for(subject.pk, lock=True)

    first = after_wait(hold, lambda: decide(keeper, subject))
    latest = after_wait(lambda: decide(keeper, subject, revision=1, granted=False), hold)
    assert latest.previous == first and not latest.granted


def test_waiting_choice_selection_rejects_the_retired_revision(keeper):
    choice = create(keeper)
    selected = choice.revisions.get()
    with pytest.raises(ValidationError, match="selection changed"):
        after_wait(
            lambda: edit(keeper, choice, is_active=False),
            lambda: gynecology.hold_choices([selected.pk]),
        )


@pytest.mark.parametrize("change", [{"requires_correlation": True}, {"is_unsatisfactory": False}])
def test_waiting_release_rechecks_classification(keeper, change):
    choice = create(keeper)
    selected = choice.revisions.get()
    with pytest.raises(ValidationError, match="selection changed"):
        after_wait(
            lambda: edit(keeper, choice, **change),
            lambda: gynecology.hold_choices([selected.pk], compatible=True),
        )


def test_waiting_grant_checks_both_accounts_after_role_removal(keeper, subject):
    with pytest.raises(ValidationError, match="active cytotechnologist"):
        after_wait(subject.groups.clear, lambda: decide(keeper, subject))
    with pytest.raises(PermissionDenied):
        after_wait(keeper.groups.clear, lambda: decide(keeper, subject))
    assert not GynecologyAuthority.objects.exists()


def test_locking_requires_a_current_read_and_a_transaction(keeper, subject):
    row = create(keeper).revisions.get()
    for hold in (
        lambda: gynecology.hold_choices([row.pk]),
        lambda: gynecology.authority_for(subject.pk, lock=True),
    ):
        with pytest.raises(RuntimeError, match="transaction"):
            hold()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with pytest.raises(RuntimeError, match="READ COMMITTED"):
                hold()
