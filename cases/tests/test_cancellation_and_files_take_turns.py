"""A cancellation and the files of the case take turns (review CC-15): a cancellation waits for a
file being added and keeps it; a writer waiting behind a cancellation checks the case again and adds
nothing. The independent review's interleavings, adopted. Its two chronology reproductions (CC-06)
stay out of the suite: review follow-up "One clock for every stored time". Synthetic data only."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.db import connection, connections, transaction

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.owners import kind_of
from attachments.services import attach
from cases.models import Case
from cases.tests.issued import cancel_case
from core.models import AuditEvent
from emergency.tests.conftest import *  # noqa: F403 - synthetic accession and access fixtures


def cancel(case, actor):
    return cancel_case(
        actor=actor,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=case.patient_id,
        reason="The clinic withdrew the synthetic referral.",
    )


def other_connection(task):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '15s'")
        return task()
    finally:
        connections.close_all()


def backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def wait_for_blocked(worker):
    deadline = time.monotonic() + 10
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker])
            if cursor.fetchone()[0]:
                return
            time.sleep(0.01)
    pytest.fail("The concurrent workflow did not wait on the open transaction")


@pytest.mark.django_db(transaction=True)
def test_cancellation_waits_for_the_shared_writer_then_preserves_its_file(
    a_case, accessioner, supervisor
):
    case = Case.objects.get(pk=a_case.pk)
    worker_pid = Queue()

    def cancelling():
        worker_pid.put(backend_pid())
        return cancel(case, supervisor)

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            (file,) = attach(
                actor=accessioner,
                owner=case,
                files=[inspect_bytes("requisition.txt", b"synthetic referral")],
            )
            completion = worker.submit(other_connection, cancelling)
            wait_for_blocked(worker_pid.get(timeout=10))
        completion.result(timeout=20)

    case.refresh_from_db()
    assert case.cancelled_at is not None
    assert Attachment.objects.filter(pk=file.pk, owner_id=str(case.pk)).exists()
    assert (
        AuditEvent.objects.filter(
            action="attachment.added", object_type="attachments.attachment", object_id=str(file.pk)
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_registered_file_policy_rechecks_after_pending_cancellation(
    a_case, accessioner, supervisor
):
    case = Case.objects.get(pk=a_case.pk)
    worker_pid = Queue()
    kind = kind_of("cases.case")

    def read_policy():
        with transaction.atomic():
            worker_pid.put(backend_pid())
            return kind.attachable(accessioner, case)

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            cancel(case, supervisor)
            completion = worker.submit(other_connection, read_policy)
            wait_for_blocked(worker_pid.get(timeout=10))
        assert completion.result(timeout=20) is False
    assert not Attachment.objects.filter(owner_type="cases.case", owner_id=str(case.pk)).exists()
