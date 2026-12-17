"""Round-two checks of D03 and D11 on PostgreSQL.

The checks that ran the reviewed predecessor service itself (loaded with `git show` from a commit
no clone holds) are not in the suite: migrations 0003 to 0005 of signout ship together, so no
installation holds that revision. The review's copies stay under
.local/review-history/2026-12-10-diagnosis/tests/.

Adapted to the fix of D03 and D15 (one clock reading per change; the order of a draft's changes is
their revision numbers and the case's history its case sequence): migration 0005 adds columns to
the tables of 0003, so the prior service runs, and rows are compared, with those columns left out
(columns_before_0005); the current service's clock is the database's, pinned through
signout.diagnosis._database_clock; direct model writes name the changes that make and release a
link (linked_in, released_in)."""

from contextlib import contextmanager
from datetime import timedelta
from unittest import mock

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from signout import diagnosis
from signout.models import Diagnosis, DiagnosisRevision
from signout.tests.conftest import *  # noqa: F403 - synthetic case, roles and dependencies
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and part ids

pytestmark = pytest.mark.django_db(transaction=True)

PRIOR = "0004_diagnosis_database_rules"
REVISED = "0005_diagnosis_revision_rules"


def migrate(name):
    MigrationExecutor(connection).migrate([("signout", name)])


@contextmanager
def original_schema():
    # Every app's latest: a later app's migration that depends on signout's (reports 0003) is
    # unapplied with it, and applied again here.
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        migrate(PRIOR)
        yield
    finally:
        MigrationExecutor(connection).migrate(latest)


@contextmanager
def clock(module, when):
    if module is diagnosis:  # adapted: the current service reads the database's clock
        with mock.patch.object(diagnosis, "_database_clock", return_value=when):
            yield
        return
    with mock.patch.object(module, "timezone", wraps=timezone) as local_clock:
        local_clock.now.return_value = when
        yield


def save(module, actor, case, parts, text, previous=None):
    return module.save_diagnosis(
        actor=actor,
        case_id=case.pk,
        parts=parts,
        text=text,
        microscopic=f"Microscopy for {text}",
        comment=f"Comment for {text}",
        diagnosis_id=previous.pk if previous else None,
        expected_revision=previous.revision if previous else None,
    )


def remove(module, actor, draft):
    return module.remove_diagnosis(
        actor=actor, case_id=draft.case_id, diagnosis_id=draft.pk, expected_revision=draft.revision
    )


def test_repeated_empty_reverse_and_reinstall_restores_size_and_rules(mine):
    def column():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT data_type, character_maximum_length FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'signout_diagnosisrevision' AND column_name = 'parts'"
            )
            return cursor.fetchone()

    with original_schema():
        for _ in range(2):
            assert column() == ("character varying", 2200)
            migrate(REVISED)
            assert column() == ("text", None)
            assert mine.assignments.count() == 1
            migrate(PRIOR)


def test_a_later_draft_reusing_a_part_begins_after_the_previous_link_was_released(
    mine, ids, pathologist
):
    a, b = ids
    with clock(diagnosis, timezone.now()):
        first = save(diagnosis, pathologist, mine, [a], "First A")
        other = save(diagnosis, pathologist, mine, [b], "First B")
        removed = remove(diagnosis, pathologist, first)
        second = save(diagnosis, pathologist, mine, [a, b], "New coverage", other)
        remove(diagnosis, pathologist, second)
        new = save(diagnosis, pathologist, mine, [a], "Next A")
    intervals = [row.links.get(part_id=a) for row in (removed, second, new)]
    assert intervals[0].released_at <= intervals[1].linked_at
    assert intervals[1].released_at <= intervals[2].linked_at
    # Added: one instant, and the case's history keeps the order the saves were made in.
    assert {link.linked_at for link in intervals} == {link.released_at for link in intervals[:2]}
    assert [
        (row.diagnosis_id, row.number)
        for row in DiagnosisRevision.objects.filter(case=mine).order_by("case_sequence")
    ] == [
        (first.pk, 1),
        (other.pk, 1),
        (first.pk, 2),
        (other.pk, 2),
        (other.pk, 3),
        (new.pk, 1),
    ]


def test_ordinary_deferred_model_writes_accept_whole_states_in_one_transaction(
    mine, ids, pathologist
):
    a, b = ids
    one = timezone.now() - timedelta(hours=1)
    two = one + timedelta(seconds=1)
    three = two + timedelta(seconds=1)
    with transaction.atomic():
        row = Diagnosis.objects.create(
            case=mine,
            text="One",
            created_by=pathologist,
            updated_by=pathologist,
            created_at=one,
            updated_at=one,
        )
        # Independent writes can record a snapshot before the links it describes are inserted.
        DiagnosisRevision.objects.create(
            diagnosis=row,
            number=1,
            text="One",
            parts="A, B",
            saved_at=one,
            saved_by=pathologist,
        )
        row.links.create(part_id=b, linked_in=1, linked_at=one)
        a_link = row.links.create(part_id=a, linked_in=1, linked_at=one)
        row.links.filter(pk=a_link.pk).update(released_in=2, released_at=two)
        Diagnosis.objects.filter(pk=row.pk).update(revision=2, text="Two", updated_at=two)
        DiagnosisRevision.objects.create(
            diagnosis=row,
            number=2,
            text="Two",
            parts="B",
            saved_at=two,
            saved_by=pathologist,
        )
        Diagnosis.objects.filter(pk=row.pk).update(
            revision=3, updated_at=three, removed_at=three, removed_by=pathologist
        )
        row.links.filter(released_at=None).update(released_in=3, released_at=three)
        DiagnosisRevision.objects.create(
            diagnosis=row,
            number=3,
            text="Two",
            parts="B",
            saved_at=three,
            saved_by=pathologist,
            removed=True,
        )
    assert list(row.revisions.order_by("number").values_list("number", "parts", "removed")) == [
        (1, "A, B", False),
        (2, "B", False),
        (3, "B", True),
    ]
    assert not row.links.filter(released_at=None).exists()
