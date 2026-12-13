"""The cutover and each lock wait use real, committed PostgreSQL transactions."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from cases.models import Case
from catalog.models import CaseKind, CaseType
from core.models import AuditEvent
from cytology.models import Workflow
from cytology.workflow import has_workflow
from histology.tests.helpers import accession_case
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .test_workflow import NONGYN, change_type

pytestmark = pytest.mark.django_db(transaction=True)


def test_upgrade_keeps_the_old_route_and_history_then_protects_the_first_new_case(
    accessioner, accession_args, nongyn, supervisor
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    args = accession_args(case_type=nongyn)
    try:
        executor.migrate([("cytology", None)])
        old = accession_case(actor=accessioner, **args)
        history = list(AuditEvent.objects.order_by("pk").values())
        before = Case.objects.values().get(pk=old.pk)
        MigrationExecutor(connection).migrate(heads)
        assert not has_workflow(old.pk)
        assert Case.objects.values().get(pk=old.pk) == before
        assert list(AuditEvent.objects.order_by("pk").values()) == history
        with pytest.raises(IntegrityError, match="Only accessioning"), transaction.atomic():
            Workflow.objects.create(case=old)
        with pytest.raises(ValidationError, match="already use"):
            change_type(supervisor, nongyn, kind=CaseKind.SURGICAL)
        with pytest.raises(IntegrityError, match="cannot switch"):
            CaseType.objects.filter(pk=nongyn.pk).update(kind=CaseKind.SURGICAL)
        current = accession_case(actor=accessioner, **args)
        assert list(Workflow.objects.values_list("pk", flat=True)) == [current.pk]
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0001"):
            MigrationExecutor(connection).migrate([("cytology", None)])
        assert has_workflow(current.pk) and not has_workflow(old.pk)
    finally:
        MigrationExecutor(connection).migrate(heads)


@pytest.mark.parametrize("sql", [False, True], ids=["catalog", "database"])
def test_type_change_waits_for_the_first_case_and_refuses_it_after_commit(
    accessioner, accession_args, supervisor, surgical, sql
):
    if sql:
        change = partial(CaseType.objects.filter(pk=surgical.pk).update, kind=NONGYN)
    else:
        change = partial(change_type, supervisor, surgical, kind=NONGYN)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            case = accession_case(actor=accessioner, **accession_args())
            pid, waiting = submit(pool, change)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(IntegrityError if sql else ValidationError, match="non-gynecologic"):
            waiting.result(timeout=WAIT)
    surgical.refresh_from_db()
    assert surgical.kind == CaseKind.SURGICAL and not has_workflow(case.pk)


@pytest.mark.parametrize("commit", [True, False])
def test_accession_waits_for_the_type_and_uses_the_committed_kind(
    accessioner, accession_args, supervisor, surgical, commit
):
    receive = partial(accession_case, actor=accessioner, **accession_args())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            change_type(supervisor, surgical, kind=NONGYN)
            pid, waiting = submit(pool, receive)
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        case = waiting.result(timeout=WAIT)
    assert has_workflow(case.pk) is commit


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_guard_decisions_refuse_an_older_snapshot(level, nongyn):
    guard = import_module("cytology.migrations.0001_initial").REVERSE_GUARD
    for sql in (guard, "UPDATE catalog_casetype SET kind = 'consultation'"):
        with (
            pytest.raises(DatabaseError, match="READ COMMITTED"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
            cursor.execute(sql)
