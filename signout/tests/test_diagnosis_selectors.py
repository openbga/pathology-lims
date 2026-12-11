"""Reading drafts: the order of the drafts, their part letters, the history and who may read.
Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied

from signout.selectors import case_drafts, draft_history, pathologist_label
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import change, draft, remove

pytestmark = pytest.mark.django_db


def test_drafts_come_in_the_order_of_their_first_part(supervisor, pathologist, mine, ids):
    second = draft(pathologist, mine, [ids[1]], "For B.")
    first = draft(pathologist, mine, [ids[0]], "For A.")
    rows = case_drafts(supervisor, mine.pk)
    assert [row.pk for row in rows] == [first.pk, second.pk]
    assert [row.parts for row in rows] == ["A", "B"]
    assert [row.first_sequence for row in rows] == sorted(row.first_sequence for row in rows)


def test_a_draft_names_its_parts_in_letter_order(supervisor, pathologist, mine, ids):
    draft(pathologist, mine, [ids[1], ids[0]], "Both.", microscopic="M", comment="C")
    (row,) = case_drafts(supervisor, mine.pk)
    assert row.parts == "A, B" and row.part_pks == (ids[0], ids[1])
    assert (row.text, row.microscopic, row.comment) == ("Both.", "M", "C")
    assert row.revision == 1 and row.updated_by == pathologist_label(pathologist)


def test_a_draft_follows_its_current_parts(supervisor, pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0], ids[1]])
    change(pathologist, made, [ids[1]], "Only B.")
    (row,) = case_drafts(supervisor, mine.pk)
    assert row.parts == "B" and row.part_pks == (ids[1],) and row.revision == 2


def test_a_removed_draft_is_not_listed_and_other_cases_are_not_mixed_in(
    supervisor, pathologist, mine, ids, another_case
):
    made = draft(pathologist, mine, [ids[0]])
    kept = draft(pathologist, mine, [ids[1]], "Kept.")
    remove(pathologist, made)
    assert [row.pk for row in case_drafts(supervisor, mine.pk)] == [kept.pk]
    assert case_drafts(supervisor, another_case.pk) == []
    assert case_drafts(supervisor, 987654) == []


def test_the_history_keeps_every_revision_oldest_first(supervisor, pathologist, mine, ids):
    one = draft(pathologist, mine, [ids[0]], "One.")
    two = draft(pathologist, mine, [ids[1]], "Two.")
    one = change(pathologist, one, [ids[0]], "One again.")
    remove(pathologist, two)
    rows = draft_history(supervisor, mine.pk)
    assert [(row.diagnosis_pk, row.number) for row in rows] == [
        (one.pk, 1),
        (two.pk, 1),
        (one.pk, 2),
        (two.pk, 2),
    ]
    assert [row.removed for row in rows] == [False, False, False, True]
    assert [row.text for row in rows] == ["One.", "Two.", "One again.", "Two."]
    assert [row.parts for row in rows] == ["A", "B", "A", "B"]
    assert {row.saved_by for row in rows} == {pathologist_label(pathologist)}
    assert [row.number_text for row in rows] == ["1", "1", "2", "2"]


def test_the_history_of_another_case_is_not_shown(supervisor, pathologist, mine, ids, another_case):
    draft(pathologist, mine, [ids[0]])
    assert draft_history(supervisor, another_case.pk) == []


def test_a_portal_account_reads_no_drafts(portal, pathologist, mine, ids):
    draft(pathologist, mine, [ids[0]])
    with pytest.raises(PermissionDenied):
        case_drafts(portal, mine.pk)
    with pytest.raises(PermissionDenied):
        draft_history(portal, mine.pk)


def test_an_inactive_account_reads_no_drafts(make_user, pathologist, mine, ids):
    draft(pathologist, mine, [ids[0]])
    gone = make_user("gone-dg", "supervisor", is_active=False)
    with pytest.raises(PermissionDenied):
        case_drafts(gone, mine.pk)
    with pytest.raises(PermissionDenied):
        draft_history(gone, mine.pk)


def test_who_reads_drafts():
    from signout.permissions import DRAFT_READERS, can_read_drafts

    assert set(DRAFT_READERS) == {"supervisor", "pathologists_assistant", "pathologist"}
    assert can_read_drafts({"pathologist"}) and can_read_drafts({"billing", "supervisor"})
    assert not can_read_drafts({"billing", "histotechnologist", "client_services"})
    assert not can_read_drafts(set())
