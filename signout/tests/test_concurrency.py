"""Competing assignments use independent PostgreSQL connections and the real services. No race may
end in a deadlock or a lock timeout; whoever comes second finds what the first saved, and a role
removed while an assignment to that account is under way waits for it. Synthetic data only."""

import random
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections, transaction

from accounts.models import User
from core.models import AuditEvent
from signout.models import Assignment
from signout.selectors import NOT_PATHOLOGIST, present_rows, unassigned_rows
from signout.services import assign_case, take_case
from signout.tests.helpers import more_cases

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 30


def fresh(user):
    """The account as the thread's own connection reads it."""
    return User.objects.get(pk=user.pk)


def race(jobs):
    """Run each job together; return ('ok', value) or ('refused', error) for each, failing on any
    database error (a deadlock or lock timeout)."""
    start = Barrier(len(jobs))

    def run(job):
        try:
            start.wait(timeout=10)
            try:
                return "ok", job()
            except ValidationError as exc:
                return "refused", exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as workers:
        futures = [workers.submit(run, job) for job in jobs]
        results = []
        for future in futures:
            try:
                results.append(future.result(timeout=60))
            except OperationalError as exc:
                pytest.fail(f"database error: {exc}")
    return results


def kinds(results):
    return [kind for kind, _ in results]


def assigner(actor, case, pathologist, seen=None, reason=""):
    def job():
        return assign_case(
            actor=fresh(actor),
            case_id=case.pk,
            pathologist=pathologist.pk,
            seen=seen,
            reason=reason,
        )

    return job


def taker(actor, case, seen=None, reason=""):
    def job():
        return take_case(actor=fresh(actor), case_id=case.pk, seen=seen, reason=reason)

    return job


def events():
    return AuditEvent.objects.filter(object_type="signout.assignment")


def refusal_of(results):
    return next(value for kind, value in results if kind == "refused")


# --- Two changes of one case --------------------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
def test_two_supervisors_assign_the_same_case_at_once(
    attempt, supervisor, assistant, pathologist, pathologist_two, ready_case
):
    results = race(
        [
            assigner(supervisor, ready_case, pathologist),
            assigner(assistant, ready_case, pathologist_two),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert "changed after this page was drawn" in " ".join(refusal_of(results).messages)
    made = Assignment.objects.get()
    assert made.pk == next(value for kind, value in results if kind == "ok").pk
    assert events().count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_a_pathologist_takes_while_a_supervisor_assigns(
    attempt, supervisor, pathologist, pathologist_two, ready_case
):
    results = race(
        [
            assigner(supervisor, ready_case, pathologist_two),
            taker(pathologist, ready_case),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert "changed after this page was drawn" in " ".join(refusal_of(results).messages)
    made = Assignment.objects.get()
    assert made.taken is (results[1][0] == "ok")
    assert events().get().action == ("case.taken" if made.taken else "case.assigned")


@pytest.mark.parametrize("attempt", range(3))
def test_two_reassignments_of_one_assignment_at_once(
    attempt, supervisor, assistant, pathologist, pathologist_two, make_user, ready_case
):
    third = make_user("patho-three", "pathologist")
    current = assign_case(
        actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
    )
    results = race(
        [
            assigner(supervisor, ready_case, pathologist_two, current.pk, "Leave."),
            assigner(assistant, ready_case, third, current.pk, "Specialty."),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert Assignment.objects.count() == 2
    assert Assignment.objects.get(sequence=2).replaces_id == current.pk
    assert events().count() == 2


@pytest.mark.parametrize("attempt", range(3))
def test_two_takers_of_one_case_at_once(attempt, pathologist, pathologist_two, ready_case):
    results = race([taker(pathologist, ready_case), taker(pathologist_two, ready_case)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert Assignment.objects.count() == 1 and events().count() == 1


def test_the_same_account_taking_twice_at_once_is_taken_once(pathologist, ready_case):
    results = race([taker(pathologist, ready_case), taker(pathologist, ready_case)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert Assignment.objects.count() == 1


# --- A role removed while an assignment is under way --------------------------------------------


def hold_assignment(supervisor, case, pathologist, assigned, release):
    """Assign inside an outer transaction that stays open until `release`: the assignment holds
    its locks, those of the pathologist's access among them, until it commits."""

    def job():
        try:
            with transaction.atomic():
                made = assign_case(
                    actor=fresh(supervisor), case_id=case.pk, pathologist=pathologist.pk, seen=None
                )
                assigned.set()
                release.wait(timeout=WAIT)
            return made, time.monotonic()
        finally:
            connections.close_all()

    return job


def remove_role(pathologist):
    def job():
        try:
            group = Group.objects.get(name="pathologist")
            with transaction.atomic():
                fresh(pathologist).groups.remove(group)
            return time.monotonic()
        finally:
            connections.close_all()

    return job


def test_a_role_removal_waits_for_an_assignment_under_way(
    supervisor, pathologist, ready_case, another_case
):
    assigned, release = Event(), Event()
    with ThreadPoolExecutor(max_workers=2) as workers:
        assigning = workers.submit(
            hold_assignment(supervisor, ready_case, pathologist, assigned, release)
        )
        assert assigned.wait(timeout=WAIT)
        removing = workers.submit(remove_role(pathologist))
        time.sleep(1.5)
        assert not removing.done(), "the removal did not wait for the assignment"
        assert not Assignment.objects.exists(), "the assignment was visible before it committed"
        release.set()
        made, committed = assigning.result(timeout=WAIT)
        removed = removing.result(timeout=WAIT)
    assert removed >= committed
    assert Assignment.objects.get().pk == made.pk
    assert not pathologist.groups.filter(name="pathologist").exists()
    # The case stays the pathologist's, and now also needs one.
    (row,) = present_rows(unassigned_rows(supervisor, "ready"))
    assert row["case_pk"] == ready_case.pk and row["needs"] == NOT_PATHOLOGIST


def test_an_assignment_after_the_removal_is_refused(supervisor, pathologist, ready_case):
    removed, release = Event(), Event()

    def removal_held():
        try:
            group = Group.objects.get(name="pathologist")
            with transaction.atomic():
                fresh(pathologist).groups.remove(group)
                removed.set()
                release.wait(timeout=WAIT)
        finally:
            connections.close_all()

    def assignment():
        try:
            return assign_case(
                actor=fresh(supervisor),
                case_id=ready_case.pk,
                pathologist=pathologist.pk,
                seen=None,
            )
        except ValidationError as exc:
            return exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        removing = workers.submit(removal_held)
        assert removed.wait(timeout=WAIT)
        assigning = workers.submit(assignment)
        time.sleep(1.5)
        assert not assigning.done(), "the assignment did not wait for the removal"
        release.set()
        removing.result(timeout=WAIT)
        result = assigning.result(timeout=WAIT)
    assert isinstance(result, ValidationError) and "pathologist" in result.message_dict
    assert not Assignment.objects.exists() and not events().exists()


def test_an_assignment_after_a_committed_removal_is_refused(supervisor, pathologist, ready_case):
    pathologist.groups.remove(Group.objects.get(name="pathologist"))
    ((kind, error),) = race([assigner(supervisor, ready_case, pathologist)])
    assert kind == "refused" and "pathologist" in error.message_dict
    assert not Assignment.objects.exists()


def test_a_deactivation_waits_for_an_assignment_under_way(supervisor, pathologist, ready_case):
    assigned, release = Event(), Event()

    def deactivate():
        try:
            user = fresh(pathologist)
            user.is_active = False
            with transaction.atomic():
                user.save()
            return time.monotonic()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assigning = workers.submit(
            hold_assignment(supervisor, ready_case, pathologist, assigned, release)
        )
        assert assigned.wait(timeout=WAIT)
        deactivating = workers.submit(deactivate)
        time.sleep(1.5)
        assert not deactivating.done(), "the deactivation did not wait for the assignment"
        release.set()
        _made, committed = assigning.result(timeout=WAIT)
        assert deactivating.result(timeout=WAIT) >= committed
    assert Assignment.objects.count() == 1
    assert not User.objects.get(pk=pathologist.pk).is_active


# --- Ordinary work, many at once ----------------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
def test_ordinary_changes_at_once_leave_whole_chains_and_no_deadlock(
    attempt,
    supervisor,
    assistant,
    pathologist,
    pathologist_two,
    make_user,
    ready_case,
    another_case,
    accessioner,
    accession_args,
    punch,
    formalin,
):
    third = make_user("patho-three", "pathologist")
    (extra,) = more_cases(
        1, accessioner=accessioner, accession_args=accession_args, punch=punch, formalin=formalin
    )
    cases = [ready_case, another_case, extra]
    assigners = [supervisor, assistant]
    pathologists = [pathologist, pathologist_two, third]
    start = Barrier(6)

    def worker(index):
        generator = random.Random(attempt * 100 + index)
        counts = {"ok": 0, "refused": 0}
        try:
            start.wait(timeout=10)
            for _ in range(12):
                case = generator.choice(cases)
                latest = Assignment.objects.filter(case_id=case.pk).order_by("-sequence").first()
                seen = latest.pk if latest else None
                holder = latest.pathologist_id if latest else None
                reason = "Balancing the workload." if latest else ""
                try:
                    if index < 2:
                        target = generator.choice([p for p in pathologists if p.pk != holder])
                        assign_case(
                            actor=fresh(assigners[index]),
                            case_id=case.pk,
                            pathologist=target.pk,
                            seen=seen,
                            reason=reason,
                        )
                    else:
                        take_case(
                            actor=fresh(pathologists[index % 3]),
                            case_id=case.pk,
                            seen=seen,
                            reason=reason,
                        )
                    counts["ok"] += 1
                except ValidationError:
                    counts["refused"] += 1
            return counts
        finally:
            connections.close_all()

    ok = 0
    with ThreadPoolExecutor(max_workers=6) as workers:
        futures = [workers.submit(worker, index) for index in range(6)]
        for future in futures:
            try:
                ok += future.result(timeout=120)["ok"]
            except OperationalError as exc:
                pytest.fail(f"database error (a deadlock or lock timeout): {exc}")

    assert ok > 0
    total = 0
    for case in cases:
        chain = list(Assignment.objects.filter(case_id=case.pk).order_by("sequence"))
        total += len(chain)
        assert [row.sequence for row in chain] == list(range(1, len(chain) + 1))
        assert chain[0].replaces_id is None if chain else True
        for before, after in zip(chain, chain[1:], strict=False):
            assert after.replaces_id == before.pk
            assert after.pathologist_id != before.pathologist_id
            assert after.reason
    assert total == ok == events().count()
