"""Independent PostgreSQL writers cannot race a part rejection or revive old evidence."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.contrib.postgres.fields import ArrayField
from django.db import DatabaseError, IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F, JSONField, Value
from django.utils import timezone

from cases.tests.test_cancellation_and_files_take_turns import other_connection
from custody.models import CustodyEvent
from cytology.models import PartRecord
from further_work import links
from further_work.status import FURTHER_WORK
from histology import checking
from histology.models import Block, Slide
from processing.models import Embedding
from processing.tests import helpers as processing
from referrals import guards
from referrals.models import DispatchLine
from requisitions.models import RejectedPart
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, raised
from requisitions.tests.test_concurrency import in_order
from signout.tests.test_review_round1_upgrade import earlier_block_columns, historical_case_stages
from stain_runs import eligibility, selectors
from stain_runs.models import Attempt, Lot, Member, Result
from stations.models import Scan

from .helpers import close, scan, scan_args, start
from .test_storage import _raw_attempt
from .test_storage_isolation import _check

pytestmark = pytest.mark.django_db(transaction=True)


def _direct_write(action, user, slide, block):
    if action == "embedding":
        return partial(
            Embedding.objects.create,
            actor=user,
            block=block,
            case_id=slide.part.case_id,
            submission_id=uuid4(),
        )
    if action == "staining":
        return partial(
            Slide.objects.filter(pk=slide.pk).update,
            stained_at=timezone.now(),
            stained_by=user,
            revision=F("revision") + 1,
        )
    first = start(user, slide)
    scan(user, first, slide)
    close(user, first)
    if action == "checking":
        return partial(_check, slide, user)

    # The original stain time makes the rescanned repeat eligible for a
    # direct result without an intervening change of the slide.
    repeat = start(user, slide)
    scan(user, repeat, slide)
    return partial(
        Result.objects.create,
        actor=user,
        run_id=repeat,
        submission_id=uuid4(),
        outcome="acceptable",
        reaction="acceptable",
        control_reference="Example",
    )


@pytest.mark.parametrize("action", ["checking", "result", "staining", "embedding"])
def test_direct_writer_cannot_pass_uncommitted_rejection(
    case, roster, material, supervisor, accessioner, reason, action
):
    slide = roster[0]
    write = _direct_write(action, supervisor, slide, material.block)
    issue = raised(accessioner, case, reason, slide.part)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            decided(accessioner, issue, "reject", reviewed_material=True)
            # The direct writer may hold a slide or run. It must give up
            # instead of waiting in reverse order or accepting its old view.
            pending = pool.submit(other_connection, write)
            with pytest.raises(OperationalError) as busy:
                pending.result(timeout=10)
            assert busy.value.__cause__.sqlstate == "55P03"
    with pytest.raises(IntegrityError), transaction.atomic():
        write()
    slide.refresh_from_db()
    assert slide.checked_at is None
    assert bool(slide.stained_at) == (action in ("checking", "result"))
    assert Result.objects.count() == int(action in ("checking", "result"))
    assert not Embedding.objects.exists()


@pytest.mark.parametrize("action", ["checking", "result", "staining", "embedding"])
def test_rejection_waits_for_direct_work_and_reads_its_committed_evidence(
    case, roster, material, supervisor, accessioner, reason, action
):
    slide = roster[0]
    write = _direct_write(action, supervisor, slide, material.block)
    issue = raised(accessioner, case, reason, slide.part)
    reject = partial(decide, **deciding(accessioner, issue, "reject", reviewed_material=True))
    if action == "checking":
        # This minimal raw check leaves the revision unchanged. It commits first
        # and stays recorded when the waiting rejection is allowed to proceed.
        in_order(write, reject, refusal=None)
        assert Slide.objects.get(pk=slide.pk).checked_at and RejectedPart.objects.exists()
    else:
        assert in_order(write, reject).code == "changed"
        assert not RejectedPart.objects.exists()
        decided(accessioner, issue, "reject", reviewed_material=True)
        assert Result.objects.count() == (2 if action == "result" else 0)
        assert bool(Slide.objects.get(pk=slide.pk).stained_at) == (action != "embedding")
        assert Embedding.objects.exists() == (action == "embedding")


def test_direct_count_rechecks_a_different_counted_case(
    case, roster, supervisor, accessioner, reason
):
    slide, _, other = roster
    run = start(supervisor, slide, other)
    scan(supervisor, run, slide)
    pending = scan_args(supervisor, run, other)
    issue = raised(accessioner, case, reason, slide.part)
    with pytest.raises(IntegrityError, match="rejected part") as refused, transaction.atomic():
        attempt = Attempt.objects.create(**_raw_attempt(supervisor, pending))
        decided(accessioner, issue, "reject", reviewed_material=True)
        Member.objects.create(expected_id=attempt.expected_id, attempt=attempt, slide=other)
    assert refused.value.__cause__.diag.constraint_name == "stain_runs_member_material"
    assert Member.objects.get().slide == slide
    assert Scan.objects.count() == CustodyEvent.objects.count() == Attempt.objects.count() == 1


@contextmanager
def before_material_guards():
    """Use the work evidence available on the historical bench schema."""
    tables = connection.introspection.table_names()
    assert DispatchLine._meta.db_table not in tables
    assert PartRecord._meta.db_table not in tables
    assert Lot._meta.db_table not in tables
    no_lots = Value([], output_field=ArrayField(JSONField()))
    screening_work = checking.screening_work
    with (
        historical_case_stages(FURTHER_WORK),
        patch.object(guards, "outstanding", DispatchLine.objects.none),
        patch.object(checking, "work_count", return_value=0),
        patch.object(checking, "screening_work", return_value=0),
        patch.object(links, "checked_locked", return_value=None),
        patch.object(eligibility, "of_run", return_value=no_lots),
        patch.object(selectors, "_lot_entries", return_value=()),
    ):
        yield
    assert checking.screening_work is screening_work


def test_joint_upgrade_preserves_earlier_bench_history_and_refuses_reversal_after_use(
    case, material, supervisor, accessioner, reason
):
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    dependencies = executor.loader.graph.forwards_plan(("stain_runs", "0004_material_guards"))
    assert {
        ("requisitions", "0003_report_guard"),
        ("stations", "0003_processing"),
        ("custody", "0001_initial"),
        ("processing", "0001_initial"),
        ("stain_runs", "0003_rejected_parts"),
    } <= set(dependencies)
    previous = [("stain_runs", "0003_rejected_parts")]
    try:
        executor.migrate(previous)
        # Earlier blocks were all local. Give the processing selector that
        # origin without asking the historical table for a later column.
        with (
            before_material_guards(),
            earlier_block_columns(),
            patch.object(Block, "objects", Block.objects.alias(received=Value(False))),
        ):
            run = processing.start(supervisor, material.block)
            first = processing.scan(supervisor, run)
            issue = raised(accessioner, case, reason, material.part)
            decided(accessioner, issue, "reject", reviewed_material=True)
            # A direct placement was possible under the earlier rules. The upgrade
            # neither changes nor removes that record.
            fields = dict(case=case, actor=supervisor, submission_id=uuid4())
            earlier = Embedding.objects.create(**fields, block=material.block)
    finally:
        MigrationExecutor(connection).migrate(original)
    assert CustodyEvent.objects.get(scan_id=first.scan_id).action == "verified"
    assert Embedding.objects.get().embedded_at == earlier.embedded_at
    # Keep all later migrations in place if the earlier guard refuses the downgrade.
    with pytest.raises(DatabaseError, match="history must be retained"), transaction.atomic():
        MigrationExecutor(connection).migrate(previous)
    assert set(original) <= set(MigrationExecutor(connection).loader.applied_migrations)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        Embedding.objects.create(
            case=case, actor=supervisor, submission_id=uuid4(), block=material.uncut
        )
