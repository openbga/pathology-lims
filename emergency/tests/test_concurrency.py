"""Emergency access under concurrent changes, on independent PostgreSQL connections with the real
services: a reveal under way holds its use, so an end or a removal of the capability waits for it,
and a reveal that starts while an end or a removal waits is decided after it, and refused."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from accounts.acting import hold_actor
from accounts.models import User
from emergency import access, services
from emergency.models import EmergencySettings, EmergencyUse, EmergencyUseEnd

from .conftest import REASONS, emergency_permission, shown

pytestmark = pytest.mark.django_db(transaction=True)

EXPLANATION = "The ward called about an urgent finding; the usual holder is away."


def start(user, case, revision=1):
    return services.start(
        actor=User.objects.get(pk=user.pk),
        case_id=case.pk,
        reason=REASONS[0],
        explanation=EXPLANATION,
        settings_revision=revision,
    )


def reveal_grant(user, case):
    """A reveal's decision in its own transaction, as the case's reveal views take it."""
    with transaction.atomic():
        actor = hold_actor(User.objects.get(pk=user.pk))
        return access.locked_grant(actor, case.pk)


def waits(future, seconds=1.0):
    """The future has not finished after `seconds`: it is waiting for a lock."""
    time.sleep(seconds)
    return not future.done()


def in_thread(function, *args, **kwargs):
    def run():
        try:
            return function(*args, **kwargs)
        finally:
            connections.close_all()

    return run


def test_an_end_waits_for_the_reveal_under_way(user_with_emergency, lab_settings, a_case):
    use = start(user_with_emergency, a_case)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            actor = hold_actor(User.objects.get(pk=user_with_emergency.pk))
            assert access.locked_grant(actor, a_case.pk) == use
            ending = worker.submit(
                in_thread(services.end, actor=user_with_emergency, use_id=use.pk)
            )
            assert waits(ending)
        ending.result(timeout=20)
    assert EmergencyUseEnd.objects.filter(use=use).exists()
    assert reveal_grant(user_with_emergency, a_case) is None


def test_a_reveal_that_starts_while_an_end_waits_reads_the_end(
    user_with_emergency, lab_settings, a_case
):
    use = start(user_with_emergency, a_case)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            # An end under way: the use locked as services.end locks it, its end written.
            EmergencyUse.objects.select_for_update(of=("self",)).get(pk=use.pk)
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO emergency_emergencyuseend (use_id, ended_at, cause, request_ref) "
                    "VALUES (%s, statement_timestamp(), 'person', '')",
                    [use.pk],
                )
            revealing = worker.submit(in_thread(reveal_grant, user_with_emergency, a_case))
            assert waits(revealing)
        assert revealing.result(timeout=20) is None


def test_removing_the_capability_waits_for_the_reveal_under_way_and_stops_the_next(
    user_with_emergency, lab_settings, a_case
):
    use = start(user_with_emergency, a_case)

    def remove():
        User.objects.get(pk=user_with_emergency.pk).user_permissions.remove(emergency_permission())

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            actor = hold_actor(User.objects.get(pk=user_with_emergency.pk))
            assert access.locked_grant(actor, a_case.pk) == use
            removing = worker.submit(in_thread(remove))
            assert waits(removing)
        removing.result(timeout=20)
    assert reveal_grant(user_with_emergency, a_case) is None


def test_deactivating_the_account_waits_and_stops_the_use(
    user_with_emergency, lab_settings, a_case
):
    use = start(user_with_emergency, a_case)

    def deactivate():
        account = User.objects.get(pk=user_with_emergency.pk)
        account.is_active = False
        account.save()

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            actor = hold_actor(User.objects.get(pk=user_with_emergency.pk))
            assert access.locked_grant(actor, a_case.pk) == use
            deactivating = worker.submit(in_thread(deactivate))
            assert waits(deactivating)
        deactivating.result(timeout=20)
    assert reveal_grant(user_with_emergency, a_case) is None


def test_two_starts_of_one_person_give_one_use(user_with_emergency, lab_settings, a_case):
    gate = Barrier(2)

    def attempt():
        gate.wait(timeout=10)
        try:
            return start(user_with_emergency, a_case).pk
        except services.AlreadyInForce as exc:
            return ("already", exc.use.pk)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [f.result(timeout=30) for f in [workers.submit(in_thread(attempt)) for _ in "ab"]]
    assert EmergencyUse.objects.count() == 1
    use = EmergencyUse.objects.get().pk
    assert sorted(map(str, results)) == sorted([str(use), str(("already", use))])


def test_a_start_decided_under_settings_saved_meanwhile_is_refused(
    user_with_emergency, reviewer, lab_settings, a_case
):
    """A settings save and a start that claims the settings the page showed: whichever waits, no
    use is ever started under settings the person did not see."""
    gate = Barrier(2)
    saved = Event()

    def save():
        gate.wait(timeout=10)
        services.save_settings(
            actor=User.objects.get(pk=reviewer.pk),
            minutes=120,
            notify_roles=["admin"],
            reasons=REASONS,
            expected_revision=1,
            reason="Synthetic change of the time limit",
        )
        saved.set()

    def begin():
        gate.wait(timeout=10)
        try:
            return start(user_with_emergency, a_case, revision=1).minutes
        except ValidationError:
            return "refused"

    with ThreadPoolExecutor(max_workers=2) as workers:
        saving = workers.submit(in_thread(save))
        starting = workers.submit(in_thread(begin))
        saving.result(timeout=30)
        outcome = starting.result(timeout=30)
    assert outcome in (30, "refused")
    assert EmergencySettings.objects.get().minutes == 120
    assert not EmergencyUse.objects.filter(minutes=120).exists()


def test_ordinary_work_at_once_never_deadlocks(
    make_user, grant_emergency, reviewer, lab_settings, a_case
):
    """Two people starting, revealing and ending on the same case, an administrator changing the
    settings and another reviewing what has ended, all at once: no deadlock, and every refusal is
    an ordinary one."""
    from django.db import OperationalError

    people = [grant_emergency(make_user(f"stress-{n}", "histotechnologist")) for n in range(2)]
    second_admin = make_user("stress-admin", "admin")
    gate = Barrier(4)
    rounds = 6
    problems = []

    def person(user):
        gate.wait(timeout=10)
        for _ in range(rounds):
            try:
                revision = EmergencySettings.objects.get().revision
                use = start(user, a_case, revision=revision)
                reveal_grant(user, a_case)
                services.end(actor=User.objects.get(pk=user.pk), use_id=use.pk)
            except ValidationError, services.AlreadyInForce:
                continue
            except OperationalError as exc:
                problems.append(repr(exc))

    def change_settings():
        gate.wait(timeout=10)
        for n in range(rounds):
            stored = EmergencySettings.objects.get()
            try:
                services.save_settings(
                    actor=User.objects.get(pk=reviewer.pk),
                    minutes=30 + 5 * ((n + 1) % 2),
                    notify_roles=["admin"],
                    reasons=REASONS,
                    expected_revision=stored.revision,
                    reason="Synthetic stress change",
                )
            except ValidationError:
                continue
            except OperationalError as exc:
                problems.append(repr(exc))

    def review():
        gate.wait(timeout=10)
        for _ in range(rounds * 2):
            for use in EmergencyUse.objects.filter(review__isnull=True):
                try:
                    services.record_review(
                        actor=User.objects.get(pk=second_admin.pk),
                        use_id=use.pk,
                        outcome="appropriate",
                        note="Synthetic stress review.",
                        shown=shown(use, second_admin),
                    )
                except ValidationError:
                    continue
                except OperationalError as exc:
                    problems.append(repr(exc))
            time.sleep(0.05)

    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = [
            workers.submit(in_thread(person, people[0])),
            workers.submit(in_thread(person, people[1])),
            workers.submit(in_thread(change_settings)),
            workers.submit(in_thread(review)),
        ]
        for future in futures:
            future.result(timeout=120)
    # Starts may all be refused for settings changed meanwhile (the claim): only no deadlock and
    # no other database failure is asserted.
    assert not problems, problems
