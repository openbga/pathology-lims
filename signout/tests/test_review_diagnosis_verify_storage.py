"""Round-two checks of D03 and D11 on PostgreSQL, including drafts written by the prior service.

Adapted to the fix of D03 and D15 (one clock reading per change; the order of a draft's changes is
their revision numbers and the case's history its case sequence): migration 0005 adds columns to
the tables of 0003, so the prior service runs, and rows are compared, with those columns left out
(columns_before_0005); the current service's clock is the database's, pinned through
signout.diagnosis._database_clock; direct model writes name the changes that make and release a
link (linked_in, released_in)."""

import functools
import subprocess
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.models import MAX_PARTS, designator_for
from core.models import AccessRecord, AuditEvent
from histology.tests.helpers import accession_case
from signout import diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic case, roles and dependencies
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and part ids
from signout.tests.diagnosis_helpers import columns_before_0005

pytestmark = pytest.mark.django_db(transaction=True)

PRIOR = "0004_diagnosis_database_rules"
REVISED = "0005_diagnosis_revision_rules"
PREVIOUS_SERVICE = "d88a161ee49eee5e42dad12bf2c517adccb1e01b:signout/diagnosis.py"


def migrate(name):
    MigrationExecutor(connection).migrate([("signout", name)])


@contextmanager
def original_schema():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes("signout")
    try:
        migrate(PRIOR)
        yield
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.fixture(scope="module")
def original_service():
    """Run the reviewed predecessor itself on its schema; the old services release their own
    links, create their own snapshots and write their own audit events."""
    worktree = Path(diagnosis.__file__).resolve().parents[1]
    source = subprocess.run(
        ["git", "show", PREVIOUS_SERVICE], cwd=worktree, check=True, capture_output=True
    ).stdout
    old = ModuleType("signout.review_previous_diagnosis")
    old.__package__ = "signout"
    exec(compile(source, PREVIOUS_SERVICE, "exec"), old.__dict__)

    def on_its_schema(service):
        @functools.wraps(service)
        def call(*args, **kwargs):
            with columns_before_0005():  # adapted: it knows nothing of 0005's columns
                return service(*args, **kwargs)

        return call

    old.save_diagnosis = on_its_schema(old.save_diagnosis)
    old.remove_diagnosis = on_its_schema(old.remove_diagnosis)
    return old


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


def archive():
    """Every row as written before 0005 (adapted: the columns 0005 adds are left out)."""
    with columns_before_0005():
        return {
            model: list(model.objects.order_by("pk").values())
            for model in (Diagnosis, DiagnosisPart, DiagnosisRevision, AuditEvent, AccessRecord)
        }


@pytest.mark.parametrize("next_action", ["change_parts", "remove"])
@pytest.mark.parametrize("legacy_clock", ["advancing", "same_instant", "second_save_earlier"])
def test_upgrade_preserves_and_keeps_editable_a_real_0004_chain(
    original_service, mine, ids, pathologist, next_action, legacy_clock
):
    a, b = ids
    start = timezone.now() - timedelta(days=1)
    second = (
        start
        + {
            "advancing": timedelta(seconds=2),
            "same_instant": timedelta(0),
            "second_save_earlier": timedelta(seconds=-2),
        }[legacy_clock]
    )
    with original_schema():
        with clock(original_service, start):
            first = save(original_service, pathologist, mine, [a], "Legacy A")
        with clock(original_service, second):
            last = save(original_service, pathologist, mine, [b], "Legacy B", first)
        assert list(
            last.revisions.order_by("number").values_list("number", "parts", "saved_at")
        ) == [(1, "A", start), (2, "B", second)]
        before = archive()
        migrate(REVISED)
        assert archive() == before
        # Added: 0005 numbered the old rows by their order, whatever their times.
        assert list(last.revisions.order_by("number").values_list("case_id", "case_sequence")) == [
            (mine.pk, 1),
            (mine.pk, 2),
        ]
        assert list(
            last.links.order_by("pk").values_list("part_id", "linked_in", "released_in")
        ) == [(a, 1, 2), (b, 2, None)]
        # A working text-only edit can mask a subsequent failure when the old B link is released.
        edited = save(diagnosis, pathologist, mine, [b], "Current B", last)
        if next_action == "change_parts":
            changed = save(diagnosis, pathologist, mine, [a], "Current A", edited)
            assert list(
                changed.links.filter(released_at=None).values_list("part_id", flat=True)
            ) == [a]
            final = remove(diagnosis, pathologist, changed)
        else:
            final = remove(diagnosis, pathologist, edited)
        assert not final.links.filter(released_at=None).exists()
        with columns_before_0005():
            kept = list(final.revisions.filter(number__lte=2).order_by("pk").values())
        assert kept == before[DiagnosisRevision]
        assert final.revisions.get(number=final.revision).removed
        assert (
            list(
                AuditEvent.objects.filter(pk__in=[e["id"] for e in before[AuditEvent]])
                .order_by("pk")
                .values()
            )
            == before[AuditEvent]
        )


def test_old_same_time_text_only_revisions_leave_their_last_link_removable(
    original_service, mine, ids, pathologist
):
    with original_schema():
        when = timezone.now() - timedelta(days=1)
        with clock(original_service, when):
            first = save(original_service, pathologist, mine, ids, "First")
            second = save(original_service, pathologist, mine, ids, "Second", first)
        migrate(REVISED)
        removed = remove(diagnosis, pathologist, second)
        assert list(
            removed.revisions.order_by("number").values_list("number", "parts", "removed")
        ) == [(1, "A, B", False), (2, "A, B", False), (3, "A, B", True)]


def test_reverse_after_migrating_a_removed_legacy_draft_preserves_its_records(
    original_service, mine, ids, pathologist
):
    with original_schema():
        with clock(original_service, timezone.now() - timedelta(days=1)):
            first = save(original_service, pathologist, mine, ids, "Archived")
            last = remove(original_service, pathologist, first)
        before = archive()
        migrate(REVISED)
        assert archive() == before
        with pytest.raises(DatabaseError, match=r"Refusing to unapply signout\.0005"):
            migrate(PRIOR)
        assert ("signout", REVISED) in MigrationExecutor(connection).loader.applied_migrations
        assert archive() == before
        assert last.revisions.count() == 2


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


def test_largest_old_coverage_can_expand_to_all_supported_parts_after_upgrade(
    original_service, pathologist, accessioner, accession_args, supervisor
):
    with original_schema():
        args = accession_args()
        args["parts"] = [dict(args["parts"][0]) for _ in range(MAX_PARTS)]
        case = accession_case(actor=accessioner, **args)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None)
        ids = list(case.parts.order_by("sequence").values_list("pk", flat=True))
        old = save(original_service, pathologist, case, ids[:557], "Legacy coverage")
        with columns_before_0005():
            first = old.revisions.get()
        assert len(first.parts) == 2200
        migrate(REVISED)
        all_parts = save(diagnosis, pathologist, case, reversed(ids), "Extended coverage", old)
        expected = ", ".join(designator_for(n) for n in range(1, MAX_PARTS + 1))
        assert len(expected) == 2780
        assert all_parts.revisions.get(number=2).parts == expected
        assert all_parts.links.filter(released_at=None).count() == MAX_PARTS
        final = remove(diagnosis, pathologist, all_parts)
        assert final.revisions.get(number=3).parts == expected
        assert final.revisions.get(number=1).parts == first.parts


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


def test_an_upgraded_draft_can_be_removed_from_its_ordinary_confirmation(
    original_service, client, settings, mine, ids, pathologist
):
    from django.urls import reverse

    when = timezone.now() - timedelta(days=1)
    with original_schema():
        with clock(original_service, when):
            first = save(original_service, pathologist, mine, ids[:1], "First specimen.")
            last = save(original_service, pathologist, mine, ids[1:], "Second specimen.", first)
        migrate(REVISED)
        client.force_login(pathologist)
        review_url = reverse("signout:case", args=[mine.pk])
        page = client.get(review_url)
        assert page.status_code == 200 and "Second specimen." in page.content.decode()
        client.raise_request_exception = False
        settings.DEBUG = False
        result = client.post(
            reverse("signout:diagnosis-remove", args=[mine.pk, last.pk]),
            {"revision": last.revision},
        )
        last.refresh_from_db()
        assert result.status_code == 302, (
            f"Confirmed Remove returned HTTP {result.status_code}, "
            f"draft revision {last.revision}, removed={last.removed_at is not None}."
        )
        assert result.url == review_url and last.removed_at is not None
