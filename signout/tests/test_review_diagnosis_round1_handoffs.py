"""Draft edits at a histology handoff, an account change and a transaction boundary."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.deactivation import deactivate, fingerprint, holdings
from cases.status import status_of
from core.models import AuditEvent
from histology.checking import handoffs, histology_work, mark_ready_again, send_back
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from signout.diagnosis import ISOLATION
from signout.models import Diagnosis
from signout.selectors import READY, unassigned_cases
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic accounts, case and bench fixtures
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its part IDs
from signout.tests.diagnosis_helpers import change, draft, events, remove

pytestmark = pytest.mark.django_db(transaction=True)


def run_independently(operation, pid=None):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '20s'")
            if pid is not None:
                cursor.execute("SELECT pg_backend_pid()")
                pid.put(cursor.fetchone()[0])
        return operation()
    finally:
        connections.close_all()


def commit_in_order(first, second):
    """Keep the first service's transaction open until PostgreSQL shows the second waiting."""
    pid = Queue()
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            first()
            pending = worker.submit(run_independently, second, pid)
            waiting_pid = pid.get(timeout=10)
            with connection.cursor() as cursor:
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [waiting_pid]
                    )
                    if cursor.fetchone()[0]:
                        break
                    if pending.done():
                        pending.result()
                        pytest.fail("The second operation finished before the first committed")
                    sleep(0.02)
                else:
                    pytest.fail("The two connections did not reach a lock wait")
        pending.result(timeout=20)


@pytest.mark.parametrize("first", ["edit", "send_back"])
def test_edit_and_send_back_preserve_both_histories_in_either_order(
    first, mine, ids, pathologist, supervisor, histotechnologist
):
    original = draft(pathologist, mine, [ids[0]], "Initial wording.")
    edit = partial(change, pathologist, original, ids, "Revised wording.")
    handoff = partial(
        send_back,
        actor=supervisor,
        case_id=mine.pk,
        reason="Review another section.",
        seen_handoffs=handoffs(mine.pk),
        seen_work=histology_work(mine.pk),
    )
    if first == "edit":
        commit_in_order(edit, handoff)
    else:
        commit_in_order(handoff, edit)

    sent = mine.send_backs.get()
    assert sent.sent_by_id == supervisor.pk and sent.resolved_at is None
    assert (
        AuditEvent.objects.get(
            action="case.sent_back", object_type=sent._meta.label_lower, object_id=str(sent.pk)
        ).actor_id
        == supervisor.pk
    )
    assert status_of(supervisor, mine) == IN_HISTOLOGY
    original.refresh_from_db()
    assert original.revision == 2 and original.text == "Revised wording."
    assert list(
        original.revisions.order_by("number").values_list("text", "parts", "saved_by_id")
    ) == [
        ("Initial wording.", "A", pathologist.pk),
        ("Revised wording.", "A, B", pathologist.pk),
    ]
    assert set(
        original.links.filter(released_at__isnull=True).values_list("part_id", flat=True)
    ) == set(ids)
    assert events("diagnosis.changed").get(object_id=str(original.pk)).actor_id == pathologist.pk
    mark_ready_again(actor=histotechnologist, case_id=mine.pk, send_back_id=sent.pk)
    assert status_of(supervisor, mine) == READY_FOR_REVIEW
    assert mine.assignments.get(replaced_by__isnull=True).pathologist_id == pathologist.pk
    assert original.revisions.count() == 2


@pytest.mark.parametrize("maintenance", ["change_role", "deactivate"])
@pytest.mark.parametrize("first", ["maintenance", "edit"])
def test_account_maintenance_and_draft_edit_share_a_commit_order(
    maintenance, first, mine, ids, pathologist, pathologist_two, supervisor, make_user
):
    original = draft(pathologist, mine, [ids[0]], "Initial wording.")
    if maintenance == "change_role":
        new_role = Group.objects.get_or_create(name="histotechnologist")[0]

        def maintain():
            pathologist.groups.set([new_role])

    else:
        owner = make_user("account-owner-dg", is_staff=True, is_superuser=True)
        maintain = partial(
            deactivate,
            actor=owner,
            account_id=pathologist.pk,
            reason="Assignment ended.",
            drawn=fingerprint(holdings(pathologist.pk)),
        )

    edit = partial(change, pathologist, original, ids, "Second wording.")
    if first == "maintenance":

        def waiting_edit():
            with pytest.raises(PermissionDenied):
                edit()

        commit_in_order(maintain, waiting_edit)
    else:
        commit_in_order(edit, maintain)

    original.refresh_from_db()
    expected = 2 if first == "edit" else 1
    assert original.revision == expected
    assert original.text == ("Second wording." if first == "edit" else "Initial wording.")
    assert (
        original.revisions.count()
        == events().filter(object_id=str(original.pk)).count()
        == expected
    )
    assert set(
        original.links.filter(released_at__isnull=True).values_list("part_id", flat=True)
    ) == set(ids[:expected])
    assert unassigned_cases(supervisor, READY).filter(pk=mine.pk).exists()

    current = mine.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two,
        seen=current.pk,
        reason="Scheduled coverage.",
    )
    resumed = change(pathologist_two, original, ids, "Covering pathologist's wording.")
    assert resumed.revision == expected + 1 and resumed.updated_by_id == pathologist_two.pk
    assert resumed.created_by_id == pathologist.pk
    assert not unassigned_cases(supervisor, READY).filter(pk=mine.pk).exists()


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("operation", ["create", "edit", "remove"])
def test_stricter_snapshot_preserves_the_edit_committed_at_read_committed(
    level, operation, mine, ids, pathologist
):
    original = draft(pathologist, mine, [ids[0]], "First wording.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        assert Diagnosis.objects.get(pk=original.pk).revision == 1
        edit = partial(change, pathologist, original, [ids[0]], "Committed wording.")
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(run_independently, edit).result(timeout=25)
        assert Diagnosis.objects.get(pk=original.pk).revision == 1
        with pytest.raises(ValidationError) as caught:
            if operation == "create":
                draft(pathologist, mine, [ids[1]], "Other wording.")
            elif operation == "edit":
                change(pathologist, original, ids, "Second edit.")
            else:
                remove(pathologist, original)
        assert caught.value.messages == [ISOLATION]

    original.refresh_from_db()
    assert (original.text, original.revision, original.removed_at) == (
        "Committed wording.",
        2,
        None,
    )
    assert Diagnosis.objects.filter(case=mine).count() == 1
    assert list(original.links.values_list("part_id", "released_at")) == [(ids[0], None)]
    assert list(original.revisions.order_by("number").values_list("text", flat=True)) == [
        "First wording.",
        "Committed wording.",
    ]
    assert sorted((event.after["revision"], event.action) for event in events()) == [
        (1, "diagnosis.drafted"),
        (2, "diagnosis.changed"),
    ]
