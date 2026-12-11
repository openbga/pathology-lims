"""Independent authorized case and bench operations agree on the case stage and its owner."""

from functools import partial

import pytest

from histology.checking import handoffs, mark_ready_again, record_checked, record_stained, send_back
from histology.microtomy import Cut, cut_slides
from histology.models import Block
from signout.selectors import HISTOLOGY, READY, unassigned_cases, worklist_cases
from signout.services import assign_case, take_case
from signout.tests.test_concurrency import race

pytestmark = pytest.mark.django_db(transaction=True)


def test_send_back_and_ready_again_while_a_case_changes_hands(
    supervisor, pathologist, pathologist_two, histotechnologist, ready_case
):
    pk = ready_case.pk
    choices = [
        partial(take_case, actor=pathologist, case_id=pk, seen=None),
        partial(
            send_back,
            actor=supervisor,
            case_id=pk,
            seen_handoffs=handoffs(pk),
            reason="Extra level.",
        ),
    ]
    (took, first), (returned, handoff) = race(choices)
    assert (took, returned) == ("ok", "ok")
    assert list(worklist_cases(supervisor, pathologist.pk, HISTOLOGY)) == [ready_case]
    assert not unassigned_cases(supervisor).exists()
    choices = [
        partial(
            assign_case,
            actor=supervisor,
            case_id=pk,
            pathologist=pathologist_two,
            seen=first.pk,
            reason="Covering the review.",
        ),
        partial(mark_ready_again, actor=histotechnologist, case_id=pk, send_back_id=handoff.pk),
    ]
    (assigned, second), (ready, _) = race(choices)
    assert (assigned, ready) == ("ok", "ok")
    assert second.replaces_id == first.pk
    assert list(worklist_cases(supervisor, pathologist_two.pk, READY)) == [ready_case]
    assert not worklist_cases(supervisor, pathologist.pk).exists()
    assert not unassigned_cases(supervisor).exists()


def test_recording_slide_steps_and_assignment_keep_both_histories(
    supervisor, pathologist, pathologist_two, histotechnologist, case, grossed, parts, he
):
    block = Block.objects.get(part=parts[0], number=1)
    (slide,) = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(block.pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )
    step = {"actor": histotechnologist, "case_id": case.pk, "slides": [slide.pk]}
    (assigned, first), (stained, _) = race(
        [
            partial(
                assign_case, actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
            ),
            partial(record_stained, **step),
        ]
    )
    assert (assigned, stained) == ("ok", "ok")
    (taken, second), (checked, _) = race(
        [
            partial(
                take_case, actor=pathologist_two, case_id=case.pk, seen=first.pk, reason="Covering."
            ),
            partial(record_checked, **step),
        ]
    )
    assert (taken, checked) == ("ok", "ok")
    assert second.replaces_id == first.pk
    slide.refresh_from_db()
    assert slide.stained_at and slide.checked_at
    assert list(worklist_cases(supervisor, pathologist_two.pk, HISTOLOGY)) == [case]


@pytest.mark.parametrize("entry", ["assign", "take"])
@pytest.mark.parametrize("maintenance", ["remove_role", "deactivate"])
def test_account_maintenance_and_assignment_hold_the_same_actor_gate(
    entry, maintenance, supervisor, pathologist, case, another_case
):
    from django.contrib.auth.models import Group
    from django.core.exceptions import PermissionDenied
    from django.db import connection, transaction

    from accounts.acting import ACCESS_GATE, INT4
    from accounts.models import User

    actor = supervisor if entry == "assign" else pathologist
    role = "supervisor" if entry == "assign" else "pathologist"

    def submit(case_id):
        if entry == "assign":
            return assign_case(actor=actor, pathologist=pathologist, case_id=case_id, seen=None)
        return take_case(actor=actor, case_id=case_id, seen=None)

    def gates():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT objid, mode FROM pg_locks WHERE pid = pg_backend_pid() "
                "AND locktype = 'advisory' AND classid = %s AND objsubid = 2 AND granted",
                [ACCESS_GATE],
            )
            return set(cursor.fetchall())

    with transaction.atomic():
        submit(case.pk)
        assert (actor.pk % INT4, "ShareLock") in gates()
        assert (pathologist.pk % INT4, "ShareLock") in gates()
    with transaction.atomic():
        account = User.objects.get(pk=actor.pk)
        if maintenance == "remove_role":
            account.groups.remove(Group.objects.get(name=role))
        else:
            account.is_active = False
            account.save(update_fields=["is_active"])
        assert (actor.pk % INT4, "ExclusiveLock") in gates()
    with pytest.raises(PermissionDenied):
        submit(another_case.pk)
    assert not another_case.assignments.exists()


@pytest.mark.parametrize("entry", ["assign", "take"])
@pytest.mark.parametrize("maintenance", ["remove_role", "deactivate"])
def test_waiting_service_observes_the_completed_actor_maintenance(
    entry, maintenance, supervisor, pathologist
):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue

    from django.contrib.auth.models import Group
    from django.core.exceptions import PermissionDenied
    from django.db import connection, connections, transaction

    from accounts.models import User
    from cases.models import Case

    actor = supervisor if entry == "assign" else pathologist
    role = "supervisor" if entry == "assign" else "pathologist"
    # This check observes the account gate alone. There is no case the worker could change.
    assert not Case.objects.exists()
    worker_id = Queue()

    def next_request():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                worker_id.put(cursor.fetchone()[0])
            with pytest.raises(PermissionDenied):
                if entry == "assign":
                    assign_case(actor=actor, pathologist=pathologist, case_id=1, seen=None)
                else:
                    take_case(actor=actor, case_id=1, seen=None)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            account = User.objects.get(pk=actor.pk)
            if maintenance == "remove_role":
                account.groups.remove(Group.objects.get(name=role))
            else:
                account.is_active = False
                account.save(update_fields=["is_active"])
            pending = worker.submit(next_request)
            pid = worker_id.get(timeout=15)
            # Observe only the two connections of this test. Require an actual wait.
            with connection.cursor() as cursor:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    time.sleep(0.02)
                else:
                    pytest.fail("The assignment did not wait for the account maintenance")
        pending.result(timeout=15)
