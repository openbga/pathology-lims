"""PostgreSQL enforces immutable rosters, observations and first matches."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.tests import issued
from core.models import AuditEvent
from custody.models import CustodyEvent
from processing import evidence, selectors, services
from processing.models import Attempt, Embedding, End, Expected, Member, Run
from processing.tests.helpers import embed_args, end_args, scan, scan_args, start
from stations.identifiers import resolve
from stations.models import Kind, Scan, Station
from stations.services import record_run_scan
from stations.submissions import Selection
from stations.tests.helpers import scan as station_scan
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db


def _check_deferred():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_all_records_are_immutable(case, material, supervisor):
    pk = start(supervisor, material.block)
    scan(supervisor, pk)
    services.end(**end_args(supervisor, pk))
    services.embed(**embed_args(supervisor, case, material.block))
    _check_deferred()
    for model in (Run, Expected, Attempt, Member, Embedding, End):
        assert model.objects.count() == 1
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {model._meta.db_table} SET id = id")
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {model._meta.db_table}")


def test_expected_rows_are_fixed_and_belong_to_the_reviewed_case(
    case, another_case, material, supervisor
):
    pk = start(supervisor, material.block)
    row = Expected.objects.values().get(run_id=pk)
    del row["id"]
    with pytest.raises(IntegrityError), transaction.atomic():
        Expected.objects.create(**(row | {"block_id": material.uncut.pk}))
    fields = dict(actor=supervisor, processor="Example", program="Demo", expected_count=1)
    for change in [
        {"processor": "  "},
        {"program": ""},
        {"expected_count": 0},
        {"started_at": timezone.now() - timedelta(days=1)},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            run = Run.objects.create(**(fields | change), submission_id=uuid4())
            Expected.objects.create(**(row | {"run_id": run.pk}))
            _check_deferred()
    with pytest.raises(IntegrityError), transaction.atomic():
        Run.objects.create(**fields, submission_id=uuid4())
        _check_deferred()
    for change in [
        {"case_id": another_case.pk},
        {"part_id": case.parts.last().pk},
        {"block_revision": 10},
        {"part_revision": 10},
        {"case_revision": 10},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            run = Run.objects.create(**fields, submission_id=uuid4())
            Expected.objects.create(**(row | change | {"run_id": run.pk}))
    assert Run.objects.count() == Expected.objects.count() == 1


def test_only_an_actual_first_match_has_membership(case, material, supervisor):
    pk = start(supervisor, material.block, material.uncut)
    first, second = Expected.objects.filter(run_id=pk).order_by("block_id")
    check = station_scan(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(scan_id=check.scan_id, expected=first)
    miss = scan_args(supervisor, pk) | {"identifier": f"{case.number}-A2"}
    wrong = services.scan(**miss)
    with pytest.raises(IntegrityError), transaction.atomic():
        Member.objects.create(expected=first, attempt=Attempt.objects.get(scan_id=wrong.scan_id))
    accepted = scan(supervisor, pk)
    repeat = scan(supervisor, pk)
    attempt = Attempt.objects.get(scan_id=accepted.scan_id)
    with pytest.raises(IntegrityError), transaction.atomic():
        Member.objects.create(expected=second, attempt=attempt)
    with pytest.raises(IntegrityError), transaction.atomic():
        Member.objects.create(expected=first, attempt=Attempt.objects.get(scan_id=repeat.scan_id))
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(expected=second, scan_id=accepted.scan_id)
    original = Scan.objects.values().get(pk=accepted.scan_id)
    del original["id"]
    for change in [
        {},
        {"outcome": "already"},
        {"scanned_id": material.uncut.pk},
        {"source_kind": "part", "source_id": material.part.pk},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Scan.objects.create(**(original | change | {"submission_id": uuid4()}))
            _check_deferred()
    assert Member.objects.get().attempt_id == attempt.pk
    assert CustodyEvent.objects.count() == Scan.objects.count() == 4


def test_ended_run_and_embedding_cannot_be_reopened_or_backdated(
    case, another_case, material, supervisor
):
    pk = start(supervisor, material.block)
    accepted = scan(supervisor, pk)
    past = timezone.now() - timedelta(days=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        End.objects.create(run_id=pk, actor=supervisor, submission_id=uuid4(), ended_at=past)
    services.end(**end_args(supervisor, pk))
    with pytest.raises(IntegrityError), transaction.atomic():
        End.objects.create(run_id=pk, actor=supervisor, submission_id=uuid4())
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(expected_id=accepted.expected_id, scan_id=accepted.scan_id)
    fields = dict(actor=supervisor, block=material.block, case=case)
    for change in [{"case": another_case}, {"embedded_at": past}]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Embedding.objects.create(**(fields | change), submission_id=uuid4())
    services.embed(**embed_args(supervisor, case, material.block))
    with pytest.raises(IntegrityError), transaction.atomic():
        Embedding.objects.create(**fields, submission_id=uuid4())


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_station_history_and_refuses_reversal_after_processing(
    case, material, supervisor
):
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    try:
        state = executor.migrate([("processing", None), ("stations", "0002_scanned_item_history")])
        old = state.apps.get_model("stations", "Scan")
        fields = dict(
            actor_id=supervisor.pk,
            case_id=case.pk,
            station="embedding",
            source_kind="block",
            source_id=material.block.pk,
            material="f" * 64,
            scanned_kind="block",
            scanned_case_id=case.pk,
            scanned_id=material.block.pk,
            outcome="matched",
        )
        earlier = old.objects.create(**fields, submission_id=uuid4())
        with pytest.raises(IntegrityError), transaction.atomic():
            old.objects.create(**(fields | {"station": "processing"}), submission_id=uuid4())
    finally:
        MigrationExecutor(connection).migrate(original)
    assert set(original) <= set(MigrationExecutor(connection).loader.applied_migrations)
    assert Scan.objects.get().scanned_at == earlier.scanned_at
    assert not Embedding.objects.exists() and not Run.objects.exists()
    assert not CustodyEvent.objects.exists()
    pk = start(supervisor, material.block)
    assert selectors.workspace(supervisor, run_id=pk).missing == 1
    scan(supervisor, pk)
    try:
        with pytest.raises(DatabaseError, match="history must be retained"):
            MigrationExecutor(connection).migrate([("processing", None)])
    finally:
        MigrationExecutor(connection).migrate(original)
    assert set(original) <= set(MigrationExecutor(connection).loader.applied_migrations)
    assert selectors.workspace(supervisor, run_id=pk).counted == 1
    assert (
        Scan.objects.count() == 2 and Attempt.objects.count() == CustodyEvent.objects.count() == 1
    )


def test_clock_behind_recorded_start_rejects_scan_and_end_without_partial_work(
    case, material, supervisor
):
    # A future start cannot commit. Inside this rollback-only transaction it
    # reproduces the view of an earlier run after a backwards clock change.
    with transaction.atomic():
        future = Run.objects.create(
            actor=supervisor,
            processor="Example",
            program="Demo",
            expected_count=1,
            submission_id=uuid4(),
            started_at=timezone.now() + timedelta(days=1),
        )
        Expected.objects.create(
            run=future,
            block=material.block,
            case=case,
            part=material.part,
            case_revision=case.revision,
            part_revision=material.part.revision,
            block_revision=material.block.revision,
        )
        fields = scan_args(supervisor, future.pk)
        finish = end_args(supervisor, future.pk)
        for action, args in [(services.scan, fields), (services.end, finish)]:
            with pytest.raises(ValidationError, match="server clock") as refusal:
                action(**args)
            assert refusal.value.code == "time_order"
        for model in (Attempt, Member, Scan, CustodyEvent, End):
            assert not model.objects.exists()
        assert not AuditEvent.objects.filter(
            action__in=(
                services.ATTEMPTED,
                services.COUNTED,
                services.ENDED,
                "stations.scanned",
                "custody.recorded",
            )
        ).exists()
        with pytest.raises(IntegrityError), transaction.atomic():
            _check_deferred()
        transaction.set_rollback(True)
    assert not Run.objects.exists()


def test_even_stale_scans_cannot_be_appended_after_case_closure(case, material, supervisor):
    pk = start(supervisor, material.block)
    fields = scan_args(supervisor, pk)
    key = fields["expected_id"]
    claim = evidence.read(supervisor, fields["token"], "scan", pk, key)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate.")
    # Probe the database below the processing service's own closure check.
    with pytest.raises(IntegrityError, match="selected processing row"), transaction.atomic():
        checked, _ = record_run_scan(
            actor=supervisor,
            target=Selection(Station.PROCESSING, case.pk, Kind.BLOCK, material.block.pk),
            submission=claim,
            item=resolve(supervisor, fields["identifier"]),
            stale=True,
        )
        Attempt.objects.create(expected_id=key, scan_id=checked.scan_id)
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()
    assert selectors.workspace(supervisor, run_id=pk).missing == 1
