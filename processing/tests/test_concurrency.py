"""Conflicting work observed in two real PostgreSQL sessions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.acting import close_access
from cases.tests import issued
from core.models import AuditEvent
from custody.models import CustodyEvent
from histology.services import withdraw_block
from labels.tests.test_concurrency import waiting
from processing import selectors, services
from processing.models import Attempt, Embedding, End, Member, Run
from processing.tests.helpers import embed_args, end_args, scan_args, start, start_args
from stations.models import Scan

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("second", ["same", "other", "rollback"])
def test_parallel_scan_counts_once_and_distinguishes_a_retry(
    material, supervisor, histotechnologist, second
):
    pk = start(supervisor, material.block)
    first = scan_args(supervisor, pk)
    competing = first if second == "same" else scan_args(histotechnologist, pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            accepted = services.scan(**first)
            pending = waiting(pool, services.scan, **competing)
            if second == "rollback":
                transaction.set_rollback(True)
        result = pending.result(timeout=20)
    if second == "same":
        assert accepted == result
    assert result.outcome == ("stale" if second == "other" else "matched")
    assert Member.objects.get().attempt.scan.actor == (
        histotechnologist if second == "rollback" else supervisor
    )
    assert Attempt.objects.count() == Scan.objects.count() == (2 if second == "other" else 1)
    assert CustodyEvent.objects.filter(action="verified").count() == 1
    assert AuditEvent.objects.filter(action=services.COUNTED).count() == 1
    assert selectors.workspace(supervisor, run_id=pk).counted == 1


@pytest.mark.parametrize("sealing", [True, False])
def test_end_and_scan_serialize_on_the_run(material, supervisor, histotechnologist, sealing):
    pk = start(supervisor, material.block)
    finish = (services.end, end_args(supervisor, pk))
    check = (services.scan, scan_args(histotechnologist, pk))
    (first, fields), (second, competing) = (finish, check) if sealing else (check, finish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first(**fields)
            pending = waiting(pool, second, **competing)
        with pytest.raises(ValidationError, match="ended" if sealing else "changed"):
            pending.result(timeout=20)
    assert End.objects.exists() == sealing
    assert Member.objects.exists() == Scan.objects.exists() == (not sealing)


@pytest.mark.parametrize("change", ["closure", "withdrawal", "role"])
def test_waiting_scan_observes_committed_change(
    case, material, supervisor, histotechnologist, change
):
    pk = start(supervisor, material.uncut)
    fields = scan_args(histotechnologist, pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "role":
                close_access([histotechnologist.pk])
                histotechnologist.groups.clear()
            elif change == "closure":
                issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate.")
            else:
                withdraw_block(
                    actor=supervisor,
                    case_id=case.pk,
                    block_id=material.uncut.pk,
                    expected_revision=1,
                    reason="Synthetic correction.",
                )
            pending = waiting(pool, services.scan, **fields)
        if change == "withdrawal":
            assert pending.result(timeout=20).outcome == "stale"
            assert CustodyEvent.objects.get().action == "observed"
        else:
            with pytest.raises(PermissionDenied if change == "role" else ValidationError):
                pending.result(timeout=20)
            assert not Scan.objects.exists()
    assert not Member.objects.exists()


def test_parallel_embedding_retains_first_operator(case, material, supervisor, histotechnologist):
    first = embed_args(supervisor, case, material.block)
    other = embed_args(histotechnologist, case, material.block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            accepted = services.embed(**first)
            pending = waiting(pool, services.embed, **other)
        result = pending.result(timeout=20)
    assert result.already and result.embedded_at == accepted.embedded_at
    assert result.embedded_by == supervisor.username
    assert Embedding.objects.get().actor == supervisor
    assert AuditEvent.objects.filter(action=services.EMBEDDED).count() == 1


def _compete(action, fields):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '20s'")
        return action(**fields)
    finally:
        connections.close_all()


def test_two_starts_take_opposite_selections_in_the_same_case_order(
    case, another_case, material, other_block, supervisor, histotechnologist, monkeypatch
):
    starts = [
        start_args(supervisor, material.block, other_block),
        start_args(histotechnologist, other_block, material.block),
    ]
    lock = services.lock_case_parts
    together = Barrier(2)
    taken = {supervisor.pk: [], histotechnologist.pk: []}

    def locked(**kwargs):
        sequence = taken[kwargs["actor"].pk]
        if not sequence:
            together.wait(timeout=10)
        sequence.append(kwargs["case_id"])
        return lock(**kwargs)

    monkeypatch.setattr(services, "lock_case_parts", locked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(_compete, services.start, fields) for fields in starts]
        assert len({result.result(timeout=30) for result in results}) == 2
    assert list(taken.values()) == [sorted([case.pk, another_case.pk])] * 2
    assert Run.objects.count() == 2 and not Member.objects.exists()


def test_mismatches_across_runs_do_not_lock_the_other_case(
    material, other_block, supervisor, histotechnologist, monkeypatch
):
    left = scan_args(supervisor, start(supervisor, material.block))
    right = scan_args(histotechnologist, start(histotechnologist, other_block))
    left["identifier"], right["identifier"] = right["identifier"], left["identifier"]
    lock = services.lock_case_parts
    together = Barrier(2)

    def locked(**kwargs):
        result = lock(**kwargs)
        together.wait(timeout=10)
        return result

    monkeypatch.setattr(services, "lock_case_parts", locked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(_compete, services.scan, fields) for fields in (left, right)]
        assert all(f.result(timeout=30).outcome == "mismatch" for f in pending)
    assert CustodyEvent.objects.filter(action="observed").count() == 2
    assert not Member.objects.exists()


def test_all_actions_require_read_committed(case, material, supervisor):
    fields = start_args(supervisor, material.block)
    pk = services.start(**fields)
    actions = [
        (services.start, fields),
        (services.scan, scan_args(supervisor, pk)),
        (services.end, end_args(supervisor, pk)),
        (services.embed, embed_args(supervisor, case, material.block)),
    ]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        for action, kwargs in actions:
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                action(**kwargs)
