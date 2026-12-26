"""The gynecologic route starts at migration and follows the locked case type."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from importlib import import_module
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from cases.models import Case
from catalog.models import CaseKind, CaseType, SpecimenType
from catalog.services import GYNECOLOGY_FIXED
from core.models import AuditEvent
from cytology.gynecology import is_gynecologic
from cytology.models import GynecologyWorkflow
from cytology.workflow import has_workflow
from histology.tests.helpers import accession_case
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .test_workflow import change_type

pytestmark = pytest.mark.django_db
GYN = CaseKind.GYN_CYTOLOGY


@pytest.mark.parametrize("kind", CaseKind.values)
def test_marker_depends_on_kind_and_survives_a_retry(accessioner, route_args, kind):
    case_type = CaseType.objects.create(
        code="LOCAL" if kind == GYN else "GYN", name="Local type", kind=kind, prefix="Z"
    )
    args = route_args(case_type=case_type, submission_id=uuid4())
    if kind == CaseKind.CLINICAL:
        args["parts"] = [{"specimen_type": SpecimenType.objects.create(code="CSF", name="CSF")}]
    with transaction.atomic():
        first = accession_case(actor=accessioner, **args)
        assert is_gynecologic(first) is (kind == GYN)
        transaction.set_rollback(True)
    assert not is_gynecologic(first.pk)
    case = accession_case(actor=accessioner, **args)
    assert accession_case(actor=accessioner, **args) == case
    assert is_gynecologic(case.pk) is (kind == GYN)
    assert has_workflow(case.pk) is (kind == CaseKind.NONGYN_CYTOLOGY)
    assert GynecologyWorkflow.objects.count() == int(kind == GYN)
    if kind == GYN:
        assert case.gynecology_workflow.pk == case.pk
        rows = GynecologyWorkflow.objects.filter(pk=case.pk)
        for change in (partial(rows.update, case_id=case.pk), rows.delete):
            with (
                pytest.raises(DatabaseError, match="cannot be updated or deleted"),
                transaction.atomic(),
            ):
                change()
    else:
        with pytest.raises(IntegrityError, match="Only accessioning"), transaction.atomic():
            GynecologyWorkflow.objects.create(case=case)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (CaseKind.SURGICAL, GYN),
        (CaseKind.CONSULTATION, GYN),
        (CaseKind.NONGYN_CYTOLOGY, GYN),
        (GYN, CaseKind.SURGICAL),
        (GYN, CaseKind.NONGYN_CYTOLOGY),
    ],
)
def test_a_used_type_keeps_its_route(accessioner, route_args, surgical, supervisor, start, end):
    kind = surgical if start == surgical.kind else change_type(supervisor, surgical, kind=start)
    case = accession_case(actor=accessioner, **route_args(case_type=kind))
    count = AuditEvent.objects.count()
    with pytest.raises(ValidationError) as refused:
        change_type(supervisor, kind, kind=end)
    assert refused.value.message_dict == {"kind": [GYNECOLOGY_FIXED]}
    with pytest.raises(IntegrityError, match="cannot switch"), transaction.atomic():
        CaseType.objects.filter(pk=kind.pk).update(kind=end)
    assert AuditEvent.objects.count() == count
    retired = change_type(supervisor, kind, name="Renamed", is_active=False)
    assert retired.kind == start and not retired.is_active
    assert is_gynecologic(case) is (start == GYN)


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_legacy_accession_and_cannot_discard_new_route(
    accessioner, accession_args, surgical, supervisor
):
    kind = change_type(supervisor, surgical, kind=GYN)
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    previous = [("cytology", "0003_screening")]
    try:
        executor.migrate(previous)
        legacy = accession_case(actor=accessioner, **accession_args(case_type=kind))
        before = Case.objects.values().get(pk=legacy.pk)
        history = list(AuditEvent.objects.order_by("pk").values())
        MigrationExecutor(connection).migrate(heads)
        assert not is_gynecologic(legacy)
        assert Case.objects.values().get(pk=legacy.pk) == before
        assert list(AuditEvent.objects.order_by("pk").values()) == history
        with pytest.raises(IntegrityError, match="Only accessioning"):
            GynecologyWorkflow.objects.create(case=legacy)
        with pytest.raises(ValidationError, match="already use"):
            change_type(supervisor, kind, kind=CaseKind.SURGICAL)
        with pytest.raises(IntegrityError, match="cannot switch"):
            CaseType.objects.filter(pk=kind.pk).update(kind=CaseKind.SURGICAL)
        new = accession_case(actor=accessioner, **accession_args(case_type=kind))
        # Dependent migrations also protect the route. Exercise its own guard separately.
        guard = import_module("cytology.migrations.0004_gynecology").REVERSE_GUARD
        with (
            pytest.raises(DatabaseError, match="Refusing to unapply cytology.0004"),
            connection.cursor() as cursor,
        ):
            cursor.execute(guard)
        with pytest.raises(DatabaseError, match="Refusing to unapply"):
            MigrationExecutor(connection).migrate(previous)
        assert is_gynecologic(new) and not is_gynecologic(legacy)
    finally:
        MigrationExecutor(connection).migrate(heads)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("sql", [False, True])
def test_a_change_waiting_for_accession_rechecks_usage(
    accessioner, accession_args, supervisor, surgical, sql
):
    if sql:
        change = partial(CaseType.objects.filter(pk=surgical.pk).update, kind=GYN)
    else:
        change = partial(change_type, supervisor, surgical, kind=GYN)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            case = accession_case(actor=accessioner, **accession_args())
            pid, waiting = submit(pool, change)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(IntegrityError if sql else ValidationError, match="gynecologic"):
            waiting.result(timeout=WAIT)
    surgical.refresh_from_db()
    assert surgical.kind == CaseKind.SURGICAL and not is_gynecologic(case)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [False, True])
def test_accession_waits_for_kind_and_reads_the_committed_value(
    accessioner, accession_args, supervisor, surgical, commit
):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            change_type(supervisor, surgical, kind=GYN)
            pid, waiting = submit(
                pool, partial(accession_case, actor=accessioner, **accession_args())
            )
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        case = waiting.result(timeout=WAIT)
    assert is_gynecologic(case) is commit
