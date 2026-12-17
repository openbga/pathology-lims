"""A held cassette remains usable. A rejected one cannot acquire new processing work."""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction

from custody.models import CustodyEvent
from processing import evidence, services
from processing.models import Attempt, Embedding, End, Expected, Member, Run
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stations.identifiers import resolve
from stations.models import Kind, Scan, Station
from stations.services import record_run_scan
from stations.submissions import Selection

from .helpers import end_args, scan_args, start

pytestmark = pytest.mark.django_db


def _match(user, row):
    fields = scan_args(user, row.run_id)
    claim = evidence.read(user, fields["token"], "scan", row.run_id, row.pk)
    checked, created = record_run_scan(
        actor=user,
        target=Selection(Station.PROCESSING, row.case_id, Kind.BLOCK, row.block_id),
        submission=claim,
        item=resolve(user, fields["identifier"]),
        stale=False,
    )
    assert created and checked.outcome == "matched"
    return checked.scan_id


@pytest.mark.parametrize("stage", ["attempt", "member"])
def test_direct_attempt_and_first_count_recheck_the_part(
    case, material, supervisor, accessioner, reason, stage
):
    issue = raised(accessioner, case, reason, material.part)
    run = start(supervisor, material.block)
    row = Expected.objects.get(run_id=run)
    with pytest.raises(IntegrityError, match="rejected part") as refused, transaction.atomic():
        matched = _match(supervisor, row)
        if stage == "member":
            pending = Attempt.objects.create(expected=row, scan_id=matched)
        decided(accessioner, issue, "reject", reviewed_material=True)
        if stage == "member":
            Member.objects.create(expected=row, attempt=pending)
        else:
            Attempt.objects.create(expected=row, scan_id=matched)
    assert refused.value.__cause__.diag.constraint_name == f"processing_{stage}_material"
    assert not any(model.objects.exists() for model in (Scan, CustodyEvent, Attempt, Member))


def test_direct_roster_and_embedding_are_blocked_but_stale_scans_and_sealing_remain(
    case, material, supervisor, accessioner, reason
):
    issue = raised(accessioner, case, reason, material.part)
    run = start(supervisor, material.block)
    waiting = scan_args(supervisor, run)
    row = Expected.objects.get(run_id=run)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        row.pk = None
        row.run = Run.objects.create(
            processor="Example",
            program="Example",
            actor=supervisor,
            submission_id=uuid4(),
            expected_count=1,
        )
        row.save(force_insert=True)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        Embedding.objects.create(
            case=case, block=material.block, actor=supervisor, submission_id=uuid4()
        )
    assert services.scan(**waiting).outcome == "stale"
    assert CustodyEvent.objects.get().action == "observed"
    services.end(**end_args(supervisor, run))
    assert End.objects.get().run_id == run
    assert Run.objects.count() == Expected.objects.count() == 1
    assert not Member.objects.exists() and not Embedding.objects.exists()


def test_a_rejected_block_of_another_case_is_only_an_observation(
    case, material, supervisor, accessioner, reason, other_block
):
    run = start(supervisor, other_block)
    issue = raised(accessioner, case, reason, material.part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    for identifier, outcome in ((f"{case.number}-A1", "mismatch"), ("Unknown", "unknown")):
        result = services.scan(**(scan_args(supervisor, run) | {"identifier": identifier}))
        assert result.outcome == outcome
        event = CustodyEvent.objects.get(scan_id=result.scan_id)
        assert event.action == "observed" and event.handler_id is None
        assert event.case_id == (case.pk if outcome == "mismatch" else None)
    assert Attempt.objects.count() == 2 and not Member.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_embedding_requires_read_committed(case, material, supervisor, level):
    with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        Embedding.objects.create(
            actor=supervisor, case=case, block=material.block, submission_id=uuid4()
        )
    assert not Embedding.objects.exists()
