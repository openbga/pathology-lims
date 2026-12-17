"""Two real transactions with the blocked PostgreSQL connection identified before commit."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.acting import close_access
from cases.tests import issued
from core import access
from core.models import AuditEvent
from labels.models import LabelIssue, LabelLayout
from labels.services import ISSUED, LAYOUT_SAVED, issue_labels
from labels.tests.helpers import configure, selected
from patients.services import create_patient

pytestmark = pytest.mark.django_db(transaction=True)


def waiting(pool, function, *args, **kwargs):
    """Return the result handle only after the worker is waiting on this transaction."""
    ready = Queue()

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '20s'")
                cursor.execute("SELECT pg_backend_pid()")
                ready.put(cursor.fetchone()[0])
            return function(*args, **kwargs)
        finally:
            connections.close_all()

    future = pool.submit(run)
    worker = ready.get(timeout=10)
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker])
            if cursor.fetchone()[0]:
                return future
            if future.done():
                future.result()
                break
            sleep(0.02)
    pytest.fail("The second transaction did not wait for the first.")


@pytest.mark.parametrize("rollback", [True, False])
def test_competing_first_issue_rechecks_after_case_lock(
    renderer,
    case,
    plain_assistant,
    supervisor,
    histotechnologist,
    rollback,
):
    configure(supervisor)
    first = selected(plain_assistant, case)
    second = selected(histotechnologist, case)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            issue_labels(**first)
            result = waiting(pool, issue_labels, **second)
            if rollback:
                transaction.set_rollback(True)
        if rollback:
            assert result.result(timeout=20).startswith(b"%PDF-")
        else:
            with pytest.raises(ValidationError, match="changed"):
                result.result(timeout=20)
    issue = LabelIssue.objects.get()
    assert issue.ordinal == 1 and issue.actor == (
        histotechnologist if rollback else plain_assistant
    )
    assert AuditEvent.objects.filter(action=ISSUED).count() == 1


def test_first_layout_and_print_wait_for_a_supervisors_save(supervisor, assistant, case):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            configure(supervisor)
            competing = waiting(pool, configure, supervisor, include_name=True)
        with pytest.raises(ValidationError, match="layout changed"):
            competing.result(timeout=20)
        assert LabelLayout.objects.count() == 1
        args = selected(assistant, case)
        with transaction.atomic():
            configure(supervisor, expected_revision=1, include_name=True)
            printing = waiting(pool, issue_labels, **args)
        with pytest.raises(ValidationError, match="layout changed"):
            printing.result(timeout=20)
    assert AuditEvent.objects.filter(action=LAYOUT_SAVED).count() == 2
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])


@pytest.mark.parametrize("loss", ["role", "capability", "patient"])
def test_a_named_issue_waiting_for_a_change_is_refused(supervisor, case, assistant, female, loss):
    configure(supervisor, include_name=True)
    args = selected(assistant, case)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if loss == "patient":
                other = create_patient(actor=supervisor, sex=female, family_name="Zznew")
                issued.move_case(
                    actor=supervisor,
                    case_id=case.pk,
                    to_patient=other.pk,
                    reason="A different patient was selected.",
                )
            else:
                close_access([assistant.pk])
                if loss == "role":
                    assistant.groups.clear()
                else:
                    assistant.user_permissions.clear()
            result = waiting(pool, issue_labels, **args)
        with pytest.raises(ValidationError if loss == "patient" else PermissionDenied):
            result.result(timeout=20)
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])


def test_snapshot_isolation_is_refused(supervisor, case):
    configure(supervisor)
    args = selected(supervisor, case)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            issue_labels(**args)
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            configure(supervisor, "slide")
