"""Independent PostgreSQL checks for the order and attribution of synthetic diagnosis histories."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from django.db import IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from signout import diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.selectors import draft_history
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic accounts and case
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and part IDs
from signout.tests.diagnosis_helpers import change, draft, remove

pytestmark = pytest.mark.django_db(transaction=True)


def ordered(case):
    return DiagnosisRevision.objects.filter(case=case).order_by("case_sequence")


def kept(case):
    """Committed state, including attribution, narrative and immutable identifiers."""
    return [
        list(query.order_by("pk").values())
        for query in (
            Diagnosis.objects.filter(case=case),
            DiagnosisPart.objects.filter(diagnosis__case=case),
            DiagnosisRevision.objects.filter(case=case),
        )
    ]


def test_handoff_preserves_two_authors_and_repeated_part_coverage_at_one_time(
    mine, ids, supervisor, pathologist, pathologist_two, monkeypatch
):
    a, b = ids
    instant = timezone.now()
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant)
    first = draft(pathologist, mine, [b, a], "First draft", microscopic="Initial", comment="One")
    initial = ordered(mine).values().get()
    first = change(pathologist, first, [b], "Separated A", microscopic="Retained B", comment="Two")
    second = draft(pathologist, mine, [a], "Separate A", microscopic="A only", comment="Three")
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two,
        seen=mine.assignments.get(replaced_by__isnull=True).pk,
        reason="Synthetic shift change",
    )
    # All saves after the handoff still land at the existing latest time.
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant - timedelta(hours=1))
    second = remove(pathologist_two, second)
    first = change(
        pathologist_two, first, [b, a], "Recombined", microscopic="Both again", comment="Four"
    )
    first = remove(pathologist_two, first)
    one, two = pathologist.pk, pathologist_two.pk
    assert list(
        ordered(mine).values_list(
            "diagnosis_id",
            "number",
            "parts",
            "removed",
            "saved_by_id",
            "text",
            "microscopic",
            "comment",
        )
    ) == [
        (first.pk, 1, "A, B", False, one, "First draft", "Initial", "One"),
        (first.pk, 2, "B", False, one, "Separated A", "Retained B", "Two"),
        (second.pk, 1, "A", False, one, "Separate A", "A only", "Three"),
        (second.pk, 2, "A", True, two, "Separate A", "A only", "Three"),
        (first.pk, 3, "A, B", False, two, "Recombined", "Both again", "Four"),
        (first.pk, 4, "A, B", True, two, "Recombined", "Both again", "Four"),
    ]
    assert list(ordered(mine).values_list("case_sequence", "saved_at")) == [
        (seq, instant) for seq in range(1, 7)
    ]
    assert [(r.diagnosis_pk, r.number) for r in draft_history(supervisor, mine.pk)] == list(
        ordered(mine).values_list("diagnosis_id", "number")
    )
    assert ordered(mine).values().get(pk=initial["id"]) == initial
    for row in (first, second):
        row.refresh_from_db()
        assert (row.created_by_id, row.updated_by_id, row.removed_by_id) == (one, two, two)
        assert row.created_at == row.updated_at == row.removed_at == instant
    assert list(
        DiagnosisPart.objects.filter(diagnosis__case=mine)
        .order_by("diagnosis_id", "part_id", "linked_in")
        .values_list("diagnosis_id", "part_id", "linked_in", "released_in")
    ) == sorted(
        [(first.pk, a, 1, 2), (first.pk, b, 1, 4), (second.pk, a, 1, 2), (first.pk, a, 3, 4)]
    )
    assert all(
        start == end == instant
        for start, end in DiagnosisPart.objects.filter(diagnosis__case=mine).values_list(
            "linked_at", "released_at"
        )
    )


def test_two_sessions_adding_different_parts_share_a_contiguous_case_history(
    mine, ids, pathologist, monkeypatch
):
    instant = timezone.now()
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant)
    start = Barrier(2)

    def save(part_id):
        try:
            actor = User.objects.get(pk=pathologist.pk)
            start.wait(timeout=15)
            return draft(actor, mine, [part_id], f"Independent reading for part {part_id}").pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(save, part_id) for part_id in ids]
        writers = {result.result(timeout=45) for result in results}
    rows = list(ordered(mine).values_list("case_sequence", "diagnosis_id", "number", "saved_at"))
    assert [(sequence, number, when) for sequence, _, number, when in rows] == [
        (1, 1, instant),
        (2, 1, instant),
    ]
    assert {pk for _, pk, _, _ in rows} == writers


def snapshot(row, *, parts, removed=False, **overrides):
    fields = dict(
        diagnosis=row,
        number=row.revision,
        text=row.text,
        microscopic=row.microscopic,
        comment=row.comment,
        saved_by_id=row.updated_by_id,
        saved_at=row.updated_at,
        parts=parts,
        removed=removed,
    )
    fields.update(overrides)
    return DiagnosisRevision.objects.create(**fields)


@pytest.mark.parametrize("seconds_back", [0, 30], ids=["tied", "clock-set-back"])
def test_replacement_started_during_a_handoff_follows_the_first_writers_removal(
    seconds_back, mine, ids, pathologist, pathologist_two, supervisor, client, monkeypatch
):
    instant = timezone.now()
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant)
    first = draft(pathologist, mine, ids, "Original wording.")
    replacement_started = Event()

    def replace():
        try:
            actor = User.objects.get(pk=pathologist_two.pk)
            replacement_started.set()
            return draft(actor, mine, ids, "Replacement wording.").pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            remove(pathologist, first)
            assign_case(
                actor=supervisor,
                case_id=mine.pk,
                pathologist=pathologist_two,
                seen=mine.assignments.get(replaced_by__isnull=True).pk,
                reason="New shift.",
            )
            next_read = instant - timedelta(seconds=seconds_back)
            monkeypatch.setattr(diagnosis, "_database_clock", lambda: next_read)
            pending = pool.submit(replace)
            assert replacement_started.wait(timeout=15)
        replacement_id = pending.result(timeout=30)
    expected = [(first.pk, 1), (first.pk, 2), (replacement_id, 1)]
    rows = ordered(mine)
    assert list(rows.values_list("diagnosis_id", "number")) == expected
    assert list(rows.values_list("saved_by_id", flat=True)) == [
        pathologist.pk,
        pathologist.pk,
        pathologist_two.pk,
    ]
    assert list(rows.values_list("saved_at", flat=True)) == [instant] * 3
    client.force_login(supervisor)
    page = client.get(reverse("signout:case", args=[mine.pk]))
    assert page.status_code == 200
    assert [(r.diagnosis_pk, r.number) for r in page.context["draft_history"]] == expected


@pytest.mark.parametrize("new_recipient", [False, True], ids=["existing-draft", "new-draft"])
@pytest.mark.parametrize("recipient_first", [False, True], ids=["release-first", "recipient-first"])
def test_atomic_transfer_commits_only_if_case_history_releases_the_part_before_reuse(
    recipient_first,
    new_recipient,
    mine,
    ids,
    pathologist,
    pathologist_two,
    supervisor,
    client,
    monkeypatch,
):
    """Model writers may group row updates and snapshot inserts into one deferred transaction."""
    a, b = ids
    instant = timezone.now()
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant)
    source = draft(pathologist, mine, [a], "Source draft")
    target = None if new_recipient else draft(pathologist, mine, [b], "Receiving draft")
    before = kept(mine)
    try:
        with transaction.atomic():
            source.links.update(released_in=2, released_at=instant)
            source.revision = 2
            source.updated_by = source.removed_by = pathologist_two
            source.removed_at = instant
            source.save(update_fields=["revision", "updated_by", "removed_by", "removed_at"])
            if new_recipient:
                target = Diagnosis.objects.create(
                    case=mine,
                    text="Replacement",
                    created_by=pathologist_two,
                    updated_by=pathologist_two,
                    created_at=instant,
                    updated_at=instant,
                )
            else:
                target.revision = 2
                target.updated_by = pathologist_two
                target.save(update_fields=["revision", "updated_by"])
            target.links.create(part_id=a, linked_at=instant, linked_in=target.revision)
            changes = [(source, "A", True), (target, "A" if new_recipient else "A, B", False)]
            if recipient_first:
                changes.reverse()
            for row, parts, removed in changes:
                snapshot(row, parts=parts, removed=removed)
    except IntegrityError:
        if not recipient_first:
            raise
        assert kept(mine) == before
        return

    release = source.revisions.get(number=2)
    reuse = target.revisions.get(number=target.revision)
    client.force_login(supervisor)
    page = client.get(reverse("signout:case", args=[mine.pk]))
    assert page.status_code == 200
    visible = [(row.diagnosis_pk, row.number) for row in page.context["draft_history"]]
    assert visible == list(ordered(mine).values_list("diagnosis_id", "number"))
    assert release.case_sequence < reuse.case_sequence, (
        f"Committed case history gives A to the recipient at {reuse.case_sequence} "
        f"but releases A from the source at {release.case_sequence}."
    )
    assert list(
        DiagnosisPart.objects.filter(part_id=a, released_in__isnull=True).values_list(
            "diagnosis_id", flat=True
        )
    ) == [target.pk]


@pytest.mark.parametrize(
    "field", ["text", "microscopic", "comment", "saved_by_id", "saved_at", "removed", "parts"]
)
def test_a_final_matching_save_does_not_mask_a_different_intermediate_snapshot(
    field, mine, ids, pathologist, pathologist_two
):
    made = draft(pathologist, mine, ids, "Initial", microscopic="Initial micro", comment="Note")
    before = kept(mine)
    at = made.updated_at + timedelta(minutes=1)
    different = {
        "text": "Other text",
        "microscopic": "Other microscopic",
        "comment": "Other comment",
        "saved_by_id": pathologist.pk,
        "saved_at": at + timedelta(seconds=1),
        "removed": True,
        "parts": "B, A",
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        for number in (2, 3):
            made.revision = number
            made.text = f"Updated wording {number}"
            made.updated_by = pathologist_two
            made.updated_at = at + timedelta(minutes=number - 2)
            made.save(update_fields=["text", "revision", "updated_by", "updated_at"])
            fields = {"parts": "A, B"}
            if number == 2:
                fields[field] = different[field]
            snapshot(made, **fields)
    assert kept(mine) == before


@pytest.mark.parametrize("field", ["created_at", "created_by", "valid"])
def test_first_save_origin_remains_the_origin_after_a_second_author_edits(
    field, mine, ids, pathologist, pathologist_two
):
    at = timezone.now()
    origin = {"created_at": at, "created_by": pathologist}
    if field == "created_at":
        origin[field] = at - timedelta(minutes=1)
    if field == "created_by":
        origin[field] = pathologist_two
    before = kept(mine)
    try:
        with transaction.atomic():
            row = Diagnosis.objects.create(
                case=mine, text="First wording", updated_at=at, updated_by=pathologist, **origin
            )
            row.links.create(part_id=ids[0], linked_in=1, linked_at=at)
            snapshot(row, parts="A")
            row.revision = 2
            row.text = "Second wording"
            row.updated_by = pathologist_two
            row.save(update_fields=["revision", "text", "updated_by"])
            snapshot(row, parts="A")
    except IntegrityError as exc:
        if field == "valid":
            raise
        assert exc.__cause__.diag.constraint_name == "diagnosis_created_by_its_first_save"
        assert kept(mine) == before
        return
    assert field == "valid", f"Committed contradictory {field} on the creation of a draft."
    assert list(ordered(mine).values_list("saved_by_id", "saved_at")) == [
        (pathologist.pk, at),
        (pathologist_two.pk, at),
    ]
    assert (row.created_by_id, row.created_at) == (pathologist.pk, at)


@pytest.mark.parametrize("mutation", ["renumber_revision", "delete_revision", "reopen_link"])
def test_published_revision_and_link_intervals_remain_append_only(mutation, mine, ids, pathologist):
    row = draft(pathologist, mine, ids, "First wording")
    change(pathologist, row, ids[1:], "Second wording")
    before = kept(mine)
    first = row.revisions.filter(number=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        if mutation == "renumber_revision":
            first.update(case_sequence=9)
        elif mutation == "delete_revision":
            first.delete()
        else:
            row.links.filter(part_id=ids[0]).update(released_at=None, released_in=None)
    assert kept(mine) == before
