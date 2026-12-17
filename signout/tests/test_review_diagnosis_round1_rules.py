"""Neighbours of D03 and D11: the database keeps every rule of a draft (migration 0005) for each
change on its own, whatever writes the rows, and the service's own saves pass them, several in one
transaction included. Each write commits (transactional tests): the rules are checked at commit.
Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction

from signout import diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its part ids
from signout.tests.diagnosis_helpers import change, draft, remove

pytestmark = pytest.mark.django_db(transaction=True)


def records():
    return {
        model: list(model.objects.order_by("pk").values())
        for model in (Diagnosis, DiagnosisPart, DiagnosisRevision)
    }


def refused_at_commit(write, match):
    """`write` (one transaction) is refused when it commits; nothing of it stays."""
    before = records()
    with pytest.raises(IntegrityError, match=match), transaction.atomic():
        write()
    assert records() == before


def test_several_service_changes_in_one_transaction_commit(pathologist, mine, ids):
    with transaction.atomic():
        made = draft(pathologist, mine, ids[:1], "First.")
        made = change(pathologist, made, ids, "Second.", comment="Both parts.")
        made = change(pathologist, made, ids[1:], "Third.")
        remove(pathologist, made)
    assert list(
        made.revisions.order_by("number").values_list("number", "parts", "comment", "removed")
    ) == [
        (1, "A", "", False),
        (2, "A, B", "Both parts.", False),
        (3, "B", "", False),
        (4, "B", "", True),
    ]


def test_an_earlier_change_of_one_transaction_is_checked_for_its_parts(pathologist, mine, ids):
    """Revision 2 names part A alone while both links were still in force; the transaction's last
    change, which does release B, agrees: the commit is still refused."""
    made = draft(pathologist, mine, ids, "Both parts.")
    second, third = (made.updated_at + timedelta(seconds=n) for n in (1, 2))

    def write():
        Diagnosis.objects.filter(pk=made.pk).update(revision=2, updated_at=second, text="Two.")
        DiagnosisRevision.objects.create(
            diagnosis=made, number=2, text="Two.", parts="A", saved_by=pathologist, saved_at=second
        )
        Diagnosis.objects.filter(pk=made.pk).update(revision=3, updated_at=third, text="Three.")
        DiagnosisPart.objects.filter(diagnosis=made, part_id=ids[1]).update(
            released_in=3, released_at=third
        )
        DiagnosisRevision.objects.create(
            diagnosis=made, number=3, text="Three.", parts="A", saved_by=pathologist, saved_at=third
        )

    refused_at_commit(write, "names the parts its draft covers")


@pytest.mark.parametrize(
    "write", ["link_without_change", "link_at_no_change", "release_without_change", "relink"]
)
def test_a_link_changes_only_with_the_change_of_its_draft(pathologist, mine, ids, write):
    made = draft(pathologist, mine, ids[:1], "Part A.")
    made = change(pathologist, made, ids[:1], "Part A, reworded.")
    link = made.links.get()

    # A link names the change that made or released it by number (migration 0005).
    def link_without_change():
        DiagnosisPart.objects.create(
            diagnosis=made, part_id=ids[1], linked_in=made.revision, linked_at=made.updated_at
        )

    def link_at_no_change():
        DiagnosisPart.objects.create(
            diagnosis=made,
            part_id=ids[1],
            linked_in=made.revision,
            linked_at=made.updated_at + timedelta(seconds=1),
        )

    def release_without_change():
        DiagnosisPart.objects.filter(pk=link.pk).update(
            released_in=made.revision, released_at=made.updated_at
        )

    def relink():
        DiagnosisPart.objects.filter(pk=link.pk).update(
            released_in=made.revision, released_at=made.updated_at
        )
        DiagnosisPart.objects.create(
            diagnosis=made, part_id=ids[0], linked_in=made.revision, linked_at=made.updated_at
        )

    matches = {
        "link_without_change": "names the parts its draft covers",
        "link_at_no_change": "linked by a change of its draft",
        "release_without_change": "in force covers at least one part",
        "relink": "neither releases nor links it again",
    }
    refused_at_commit(locals()[write], matches[write])


def test_a_removal_names_the_parts_it_released(pathologist, mine, ids):
    made = draft(pathologist, mine, ids, "Both parts.")
    later = made.updated_at + timedelta(seconds=1)

    def write():
        Diagnosis.objects.filter(pk=made.pk).update(
            revision=2, updated_at=later, removed_at=later, removed_by=pathologist
        )
        DiagnosisPart.objects.filter(diagnosis=made).update(released_in=2, released_at=later)
        DiagnosisRevision.objects.create(
            diagnosis=made,
            number=2,
            text=made.text,
            parts="A",
            removed=True,
            saved_by=pathologist,
            saved_at=later,
        )

    refused_at_commit(write, "names the parts it covered until then")


def test_a_draft_written_at_a_stricter_isolation_is_refused_at_commit(pathologist, mine, ids):
    made = draft(pathologist, mine, ids[:1], "Part A.")
    later = made.updated_at + timedelta(seconds=1)

    def write():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        Diagnosis.objects.filter(pk=made.pk).update(revision=2, updated_at=later, text="Two.")
        DiagnosisRevision.objects.create(
            diagnosis=made, number=2, text="Two.", parts="A", saved_by=pathologist, saved_at=later
        )

    refused_at_commit(write, "only at READ COMMITTED")


def test_the_service_records_a_change_at_the_last_ones_time_when_its_clock_is_behind(
    pathologist, mine, ids, monkeypatch
):
    """Adapted to the fix of D03 and D15: the order of a draft's changes is their numbers, so a
    clock that reads earlier than the last change gives the last change's time (a tie), not a
    microsecond later; the clock is the database's."""
    made = draft(pathologist, mine, ids[:1], "Part A.")
    behind = made.updated_at - timedelta(minutes=5)
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: behind)
    changed = change(pathologist, made, ids, "Both parts.")
    removed = remove(pathologist, changed)
    times = list(made.revisions.order_by("number").values_list("saved_at", flat=True))
    assert times == [made.updated_at] * 3
    assert removed.removed_at == removed.updated_at == times[-1]


def test_a_revision_keeps_the_letters_of_every_part_of_a_case_as_text():
    field = DiagnosisRevision._meta.get_field("parts")
    assert field.get_internal_type() == "TextField" and field.max_length is None
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name = 'signout_diagnosisrevision' AND column_name = 'parts'"
        )
        assert cursor.fetchone() == ("text",)
