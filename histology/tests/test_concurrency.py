"""Competing grossing changes use independent PostgreSQL connections and the real services."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections

from accounts.models import User
from core.models import AuditEvent
from histology.models import Block, Grossing
from histology.services import add_blocks, gross_part

pytestmark = pytest.mark.django_db(transaction=True)

DETAILS = {"description": "Synthetic gross description.", "submission": "entire"}


def race(jobs):
    """Run each job (a callable taking its own User fetched on its own connection) together; return
    ('ok', value) or ('refused', error) for each, failing on any database error."""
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
            except OperationalError as exc:  # a deadlock or lock timeout
                pytest.fail(f"database error: {exc}")
    return results


def numbers(part):
    return list(Block.objects.filter(part=part).order_by("number").values_list("number", flat=True))


def test_two_additions_with_the_same_first_number(assistant, supervisor, case, parts, grossed):
    def add(user, note):
        def job():
            return add_blocks(
                actor=User.objects.get(pk=user.pk),
                case_id=case.pk,
                part_id=parts[0].pk,
                first_number=3,
                blocks=[note, note + " 2"],
            )

        return job

    results = race([add(assistant, "first"), add(supervisor, "second")])
    kinds = sorted(kind for kind, _ in results)
    assert kinds == ["ok", "refused"]
    refusal = next(value for kind, value in results if kind == "refused")
    assert "meanwhile" in refusal.messages[0] and "now A5" in refusal.messages[0]
    assert numbers(parts[0]) == [1, 2, 3, 4]
    assert AuditEvent.objects.filter(action="block.created").count() == 4


def test_two_people_gross_the_same_part(assistant, supervisor, case, parts):
    def gross(user, note):
        def job():
            return gross_part(
                actor=User.objects.get(pk=user.pk),
                case_id=case.pk,
                part_id=parts[0].pk,
                tissue_kept=False,
                blocks=[note],
                **DETAILS,
            )

        return job

    results = race([gross(assistant, "one"), gross(supervisor, "two")])
    assert sorted(kind for kind, _ in results) == ["ok", "refused"]
    refusal = next(value for kind, value in results if kind == "refused")
    assert "grossed by" in refusal.messages[0]
    assert Grossing.objects.filter(part=parts[0]).count() == 1
    assert numbers(parts[0]) == [1]
    assert AuditEvent.objects.filter(action="grossing.recorded").count() == 1


def test_additions_to_two_parts_of_one_case_both_succeed(assistant, supervisor, case, parts):
    for part in parts:
        gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=part.pk,
            tissue_kept=False,
            blocks=["Base"],
            **DETAILS,
        )

    def add(user, part, count):
        def job():
            return add_blocks(
                actor=User.objects.get(pk=user.pk),
                case_id=case.pk,
                part_id=part.pk,
                first_number=2,
                blocks=[f"note {i}" for i in range(count)],
            )

        return job

    results = race([add(assistant, parts[0], 2), add(supervisor, parts[1], 3)])
    assert [kind for kind, _ in results] == ["ok", "ok"]
    assert numbers(parts[0]) == [1, 2, 3]
    assert numbers(parts[1]) == [1, 2, 3, 4]
