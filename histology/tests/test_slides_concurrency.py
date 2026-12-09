"""Competing slide changes use independent PostgreSQL connections and the real services."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections

from accounts.models import User
from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from histology.services import withdraw_block

pytestmark = pytest.mark.django_db(transaction=True)


def race(jobs):
    """Run each job together; return ('ok', value) or ('refused', error) for each, failing on any
    database error (a deadlock or lock timeout)."""
    start = Barrier(len(jobs))

    def run(job):
        try:
            start.wait(timeout=10)
            try:
                return "ok", job()
            except ValidationError as exc:
                return "refused", exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as workers:
        futures = [workers.submit(run, job) for job in jobs]
        results = []
        for future in futures:
            try:
                results.append(future.result(timeout=60))
            except OperationalError as exc:
                pytest.fail(f"database error: {exc}")
    return results


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def test_two_people_cut_the_same_block_with_the_same_first(
    histotechnologist, supervisor, case, blocks
):
    def cutter(user, count):
        def job():
            return cut_slides(
                actor=User.objects.get(pk=user.pk),
                case_id=case.pk,
                cuts=[Cut(blocks[0].pk, 1, count)],
                kind="unstained",
            )

        return job

    results = race([cutter(histotechnologist, 2), cutter(supervisor, 3)])
    assert sorted(kind for kind, _ in results) == ["ok", "refused"]
    won = next(value for kind, value in results if kind == "ok")
    refusal = next(value for kind, value in results if kind == "refused")
    assert f"A1-{len(won) + 1}" in refusal.messages[0]
    numbers = list(
        Slide.objects.filter(block=blocks[0]).order_by("number").values_list("number", flat=True)
    )
    assert numbers == list(range(1, len(won) + 1))
    assert AuditEvent.objects.filter(action="slide.cut").count() == len(won)


@pytest.mark.parametrize("attempt", range(4))
def test_cutting_while_the_block_is_withdrawn(attempt, histotechnologist, assistant, case, blocks):
    def cutter():
        return cut_slides(
            actor=User.objects.get(pk=histotechnologist.pk),
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )

    def withdrawer():
        return withdraw_block(
            actor=User.objects.get(pk=assistant.pk),
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=1,
            reason="Wrong block",
        )

    cut_result, withdraw_result = race([cutter, withdrawer])
    block = Block.objects.get(pk=blocks[0].pk)
    slides = Slide.objects.filter(block=block).count()
    if cut_result[0] == "ok":
        assert withdraw_result[0] == "refused"
        assert slides == 1 and block.withdrawn_at is None
    else:
        assert withdraw_result[0] == "ok"
        assert slides == 0 and block.withdrawn_at is not None
    assert not (slides and block.withdrawn_at)


def test_cuts_of_two_blocks_by_two_people_both_succeed(histotechnologist, supervisor, case, blocks):
    def cutter(user, block):
        def job():
            return cut_slides(
                actor=User.objects.get(pk=user.pk),
                case_id=case.pk,
                cuts=[Cut(block.pk, 1, 2)],
                kind="unstained",
            )

        return job

    results = race([cutter(histotechnologist, blocks[0]), cutter(supervisor, blocks[1])])
    assert [kind for kind, _ in results] == ["ok", "ok"]
    assert Slide.objects.count() == 4
