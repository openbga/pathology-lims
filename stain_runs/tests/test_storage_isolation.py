"""A direct write must not rely on a superseded snapshot of the run ledger."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, connections, transaction
from django.utils import timezone

from histology.models import Slide
from labels.tests.test_concurrency import waiting
from stain_runs.models import Attempt, Expected, Member, Result, Run
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db(transaction=True)


def _check(slide, actor):
    return Slide.objects.filter(pk=slide.pk).update(checked_at=timezone.now(), checked_by=actor)


def _count(actor, run_id, slide, *, finish):
    try:
        with transaction.atomic():
            scan(actor, run_id, slide)
            if finish:
                close(actor, run_id, "unacceptable")
    finally:
        connections.close_all()


def test_direct_check_cannot_use_an_earlier_acceptable_snapshot(roster, supervisor):
    slide = roster[0]
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    close(supervisor, first)
    slide.refresh_from_db()
    repeat = start(supervisor, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(IntegrityError, match="READ COMMITTED") as refused, transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            assert Result.objects.get().outcome == "acceptable"
            pool.submit(_count, supervisor, repeat, slide, finish=True).result(timeout=20)
            assert Result.objects.get().outcome == "acceptable"
            _check(slide, supervisor)
    assert refused.value.__cause__.diag.constraint_name == "stain_runs_check_slide"
    assert Result.objects.get(run_id=repeat).outcome == "unacceptable"
    current = Slide.objects.get(pk=slide.pk)
    assert current.revision == slide.revision and current.checked_at is None


def test_direct_abandonment_cannot_use_a_previously_empty_roster(roster, supervisor):
    slide = roster[0]
    run = start(supervisor, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(IntegrityError, match="READ COMMITTED") as refused, transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            assert not Member.objects.exists()
            pool.submit(_count, supervisor, run, slide, finish=False).result(timeout=20)
            assert not Member.objects.exists()
            Result.objects.create(
                run_id=run,
                actor=supervisor,
                submission_id=uuid4(),
                outcome="abandoned",
                reason="No slides counted.",
            )
    assert refused.value.__cause__.diag.constraint_name == "stain_runs_result_check"
    assert Member.objects.get().slide_id == slide.pk and not Result.objects.exists()
    close(supervisor, run)


@pytest.mark.parametrize("outcome", ["acceptable", "unacceptable"])
def test_direct_check_reads_the_repeat_committed_while_waiting(roster, supervisor, outcome):
    slide = roster[0]
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    close(supervisor, first)
    repeat = start(supervisor, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            scan(supervisor, repeat, slide)
            close(supervisor, repeat, outcome)
            pending = waiting(pool, _check, slide, supervisor)
        if outcome == "acceptable":
            assert pending.result(timeout=20) == 1
        else:
            with pytest.raises(IntegrityError, match="required control"):
                pending.result(timeout=20)
    slide.refresh_from_db()
    assert bool(slide.checked_at) == (outcome == "acceptable")


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_every_direct_ledger_insert_requires_read_committed(roster, supervisor, level):
    slide = roster[0]
    run = start(supervisor, slide)
    scan(supervisor, run, slide)
    close(supervisor, run)
    for model, rule in (
        (Run, "stain_runs_start"),
        (Expected, "stain_runs_expected_check"),
        (Attempt, "stain_runs_attempt_check"),
        (Member, "stain_runs_member_check"),
        (Result, "stain_runs_result_check"),
    ):
        fields = model.objects.values().get()
        del fields["id"]
        with pytest.raises(IntegrityError, match="READ COMMITTED") as refused, transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
            model.objects.create(**fields)
        assert refused.value.__cause__.diag.constraint_name == rule
