"""The database rules of diagnosis drafts, whatever changes the rows: written here around the
service with queryset updates, deletes and raw creates (migration 0004, and the row checks of
0005). Workflow is not decided here: who writes is the service's rule. Synthetic data only.

A write these rules accept may still leave the rows disagreeing with one another, which 0005
refuses at commit (test_review_diagnosis_round1_storage and _rules): such writes are made inside
`undone()`, which rolls them back before the test's transaction checks its deferred rules."""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import change, draft, remove

pytestmark = pytest.mark.django_db


def refused(call, match=None, error=DatabaseError):
    with pytest.raises(error, match=match), transaction.atomic():
        call()


class Undone(Exception):
    pass


@contextmanager
def undone():
    """Writes each statement accepts, rolled back before the commit checks of 0005 see them."""
    with pytest.raises(Undone), transaction.atomic():
        yield
        raise Undone


@pytest.fixture
def made(pathologist, mine, ids):
    return draft(pathologist, mine, [ids[0]], "First.")


@pytest.fixture
def twice(pathologist, made, ids):
    return change(pathologist, made, [ids[0]], "Second.")


@pytest.fixture
def gone(pathologist, twice):
    return remove(pathologist, twice)


# --- Revisions ----------------------------------------------------------------------------------


def test_a_revision_is_never_changed(made):
    row = DiagnosisRevision.objects.get(diagnosis=made)
    row.text = "Rewritten."
    refused(row.save, "never changed or deleted")
    refused(lambda: DiagnosisRevision.objects.filter(pk=row.pk).update(removed=True))
    assert DiagnosisRevision.objects.get(pk=row.pk).text == "First."


def test_a_revision_is_never_deleted(made):
    refused(lambda: DiagnosisRevision.objects.filter(diagnosis=made).delete(), "never changed")
    assert DiagnosisRevision.objects.count() == 1


def test_a_revision_is_added_once_per_number(pathologist, made):
    with undone():
        DiagnosisRevision.objects.create(
            diagnosis=made, number=2, text="x", parts="A", saved_by=pathologist
        )
        refused(
            lambda: DiagnosisRevision.objects.create(
                diagnosis=made, number=2, text="y", parts="A", saved_by=pathologist
            ),
            error=IntegrityError,
        )
    refused(
        lambda: DiagnosisRevision.objects.create(
            diagnosis=made, number=0, text="x", parts="A", saved_by=pathologist
        ),
        error=IntegrityError,
    )
    assert DiagnosisRevision.objects.count() == 1


# --- Drafts -------------------------------------------------------------------------------------


def test_a_draft_is_never_deleted(made):
    refused(lambda: Diagnosis.objects.filter(pk=made.pk).delete())  # protected by its history
    assert Diagnosis.objects.filter(pk=made.pk).exists()


def test_a_draft_with_no_history_is_never_deleted_either(pathologist, mine):
    when = timezone.now()  # its creation and its first change: one time
    with undone():
        bare = Diagnosis.objects.create(
            case=mine,
            text="Bare.",
            created_by=pathologist,
            created_at=when,
            updated_by=pathologist,
            updated_at=when,
        )
        refused(lambda: Diagnosis.objects.filter(pk=bare.pk).delete(), "never deleted")
        refused(bare.delete, "never deleted")
        assert Diagnosis.objects.filter(pk=bare.pk).exists()


def test_a_draft_keeps_its_case(made, another_case):
    refused(
        lambda: Diagnosis.objects.filter(pk=made.pk).update(case=another_case, revision=2),
        "keeps its case",
    )
    assert Diagnosis.objects.get(pk=made.pk).case_id != another_case.pk


def test_a_draft_keeps_who_started_it_and_when(made, supervisor):
    refused(
        lambda: Diagnosis.objects.filter(pk=made.pk).update(created_by=supervisor, revision=2),
        "keeps its case",
    )
    refused(
        lambda: Diagnosis.objects.filter(pk=made.pk).update(
            created_at=made.created_at + timedelta(seconds=1), revision=2
        ),
        "keeps its case",
    )


def test_a_revision_does_not_decrease_or_stand_still(twice):
    assert twice.revision == 2
    refused(lambda: Diagnosis.objects.filter(pk=twice.pk).update(revision=1), "only grows")
    refused(
        lambda: Diagnosis.objects.filter(pk=twice.pk).update(revision=2, text="x"), "only grows"
    )
    refused(lambda: Diagnosis.objects.filter(pk=twice.pk).update(text="x"), "only grows")
    assert Diagnosis.objects.get(pk=twice.pk).revision == 2


def test_a_revision_grows_by_one_and_never_back_in_time(made):
    """The order of a draft's changes is their numbers; their times may tie, never go back."""
    later = made.updated_at + timedelta(seconds=1)
    refused(
        lambda: Diagnosis.objects.filter(pk=made.pk).update(revision=5, updated_at=later),
        "takes the next revision number",
    )
    refused(
        lambda: Diagnosis.objects.filter(pk=made.pk).update(
            revision=2, updated_at=made.updated_at - timedelta(microseconds=1)
        ),
        "at or after the time of the one before it",
    )
    with undone():
        assert Diagnosis.objects.filter(pk=made.pk).update(revision=2) == 1  # a tie
    refused(
        lambda: Diagnosis.objects.create(
            case=made.case,
            text="x",
            revision=2,
            created_by=made.created_by,
            updated_by=made.created_by,
        ),
        "starts at revision 1",
    )
    with undone():
        assert Diagnosis.objects.filter(pk=made.pk).update(revision=2, updated_at=later) == 1


def test_a_removal_is_the_drafts_change(pathologist, supervisor, twice):
    later = twice.updated_at + timedelta(seconds=1)
    for removal in (
        {"removed_at": twice.updated_at, "removed_by": pathologist},
        {"removed_at": later, "removed_by": supervisor},
    ):
        refused(
            lambda removal=removal: Diagnosis.objects.filter(pk=twice.pk).update(
                revision=3, updated_at=later, updated_by=pathologist, **removal
            ),
            error=IntegrityError,
        )
    assert Diagnosis.objects.get(pk=twice.pk).removed_at is None


def test_a_removed_draft_is_not_changed_again(gone):
    refused(
        lambda: Diagnosis.objects.filter(pk=gone.pk).update(revision=9, text="Back."),
        "not changed again",
    )
    refused(
        lambda: Diagnosis.objects.filter(pk=gone.pk).update(
            revision=9, removed_at=None, removed_by=None
        ),
        "not changed again",
    )
    assert Diagnosis.objects.get(pk=gone.pk).removed_at is not None


def test_a_draft_cannot_start_removed(pathologist, mine):
    refused(
        lambda: Diagnosis.objects.create(
            case=mine,
            text="x",
            created_by=pathologist,
            updated_by=pathologist,
            removed_at=timezone.now(),
            removed_by=pathologist,
        ),
        "saved before it is removed",
    )
    assert not Diagnosis.objects.exists()


def test_a_draft_needs_text_and_a_whole_removal(pathologist, mine):
    refused(
        lambda: Diagnosis.objects.create(
            case=mine, text="  ", created_by=pathologist, updated_by=pathologist
        ),
        error=IntegrityError,
    )
    assert not Diagnosis.objects.exists()


# --- Part links ---------------------------------------------------------------------------------


def link_of(made):
    return DiagnosisPart.objects.get(diagnosis=made, released_at__isnull=True)


def test_a_link_for_a_removed_draft_is_refused(gone, ids):
    refused(lambda: DiagnosisPart.objects.create(diagnosis=gone, part_id=ids[1]), "draft in force")
    assert not DiagnosisPart.objects.filter(part_id=ids[1]).exists()


def test_a_link_for_a_part_of_another_case_is_refused(made, another_case):
    other = another_case.parts.get()
    refused(lambda: DiagnosisPart.objects.create(diagnosis=made, part=other), "own case only")


def test_a_link_cannot_be_made_already_released(made, ids):
    refused(
        lambda: DiagnosisPart.objects.create(
            diagnosis=made, part_id=ids[1], released_at=timezone.now()
        ),
        "made in force",
    )


def test_a_link_keeps_its_draft_part_and_time(pathologist, mine, made, ids):
    other = draft(pathologist, mine, [ids[1]], "Other.")
    link = link_of(made)
    refused(
        lambda: DiagnosisPart.objects.filter(pk=link.pk).update(part_id=ids[1]), "keeps its draft"
    )
    refused(
        lambda: DiagnosisPart.objects.filter(pk=link.pk).update(diagnosis=other), "keeps its draft"
    )
    refused(
        lambda: DiagnosisPart.objects.filter(pk=link.pk).update(
            linked_at=link.linked_at + timedelta(seconds=1)
        ),
        "keeps its draft",
    )
    assert link_of(made).part_id == ids[0]


def test_a_link_is_released_once(made):
    link = link_of(made)
    with undone():
        assert (
            DiagnosisPart.objects.filter(pk=link.pk).update(
                released_in=2, released_at=timezone.now()
            )
            == 1
        )
        refused(
            lambda: DiagnosisPart.objects.filter(pk=link.pk).update(
                released_in=3, released_at=timezone.now()
            ),
            "released once",
        )
        refused(
            lambda: DiagnosisPart.objects.filter(pk=link.pk).update(released_at=None),
            "released once",
        )


def test_a_link_is_never_deleted(made):
    refused(lambda: DiagnosisPart.objects.filter(diagnosis=made).delete(), "never deleted")
    refused(link_of(made).delete, "never deleted")
    assert DiagnosisPart.objects.filter(diagnosis=made).count() == 1


def test_a_part_has_one_link_in_force(pathologist, mine, made, ids):
    other = draft(pathologist, mine, [ids[1]], "Other.")
    refused(
        lambda: DiagnosisPart.objects.create(diagnosis=other, part_id=ids[0], linked_in=1),
        "diagnosis_part_once",
        error=IntegrityError,
    )
    refused(
        lambda: DiagnosisPart.objects.create(diagnosis=made, part_id=ids[0], linked_in=1),
        "diagnosis_part_once",
        error=IntegrityError,
    )
    assert DiagnosisPart.objects.filter(part_id=ids[0], released_at__isnull=True).count() == 1


def test_a_part_released_may_be_linked_again(made, ids):
    link = link_of(made)
    with undone():
        DiagnosisPart.objects.filter(pk=link.pk).update(released_in=2, released_at=timezone.now())
        DiagnosisPart.objects.create(diagnosis=made, part_id=ids[0], linked_in=3)
        assert DiagnosisPart.objects.filter(part_id=ids[0]).count() == 2


def test_a_link_keeps_the_change_that_made_it(made):
    link = link_of(made)
    refused(
        lambda: DiagnosisPart.objects.filter(pk=link.pk).update(linked_in=2),
        "keeps the change of its draft that made it",
    )
    assert link_of(made).linked_in == 1


def test_a_link_is_released_by_the_number_and_time_of_a_later_change(made):
    link = link_of(made)
    now = timezone.now()
    for release in (
        {"released_at": now},  # no change named
        {"released_in": 2},  # no time
        {"released_in": 1, "released_at": now},  # the change that made it
    ):
        refused(
            lambda release=release: DiagnosisPart.objects.filter(pk=link.pk).update(**release),
            "diagnosis_part_released_whole",
            error=IntegrityError,
        )
    assert link_of(made).released_in is None


# --- The case's draft history -------------------------------------------------------------------


def revision_values(made, **values):
    return {
        "diagnosis": made,
        "number": 2,
        "text": made.text,
        "parts": "A",
        "saved_by": made.updated_by,
        "saved_at": made.updated_at,
        **values,
    }


def test_a_revision_without_its_case_or_place_takes_them(made, mine):
    with undone():
        added = DiagnosisRevision.objects.create(**revision_values(made))
        assert DiagnosisRevision.objects.filter(pk=added.pk).values_list(
            "case_id", "case_sequence"
        ).get() == (mine.pk, 2)


def test_a_revision_is_of_its_drafts_case_at_the_cases_next_place(made, another_case):
    refused(
        lambda: DiagnosisRevision.objects.create(**revision_values(made, case=another_case)),
        "of its draft's case",
    )
    for place in (1, 3):
        refused(
            lambda place=place: DiagnosisRevision.objects.create(
                **revision_values(made, case_sequence=place)
            ),
            "next number of its case's draft history",
        )
    assert DiagnosisRevision.objects.filter(diagnosis=made).count() == 1


def test_a_revision_follows_the_one_before_it_in_its_draft(made):
    refused(
        lambda: DiagnosisRevision.objects.create(**revision_values(made, number=3)),
        "saved after the one before it",
    )


def test_the_cases_history_never_goes_back_in_time_and_may_tie(pathologist, mine, made, ids):
    other = draft(pathologist, mine, [ids[1]], "Other.")
    latest = DiagnosisRevision.objects.get(diagnosis=other).saved_at
    refused(
        lambda: DiagnosisRevision.objects.create(
            **revision_values(made, saved_at=latest - timedelta(microseconds=1))
        ),
        "recorded in time order",
    )
    with undone():
        assert DiagnosisRevision.objects.create(**revision_values(made, saved_at=latest)).pk


def test_a_drafts_creation_is_its_first_revision(pathologist, supervisor, mine):
    when = timezone.now()
    for origin in (
        {"created_by": supervisor, "created_at": when},
        {"created_by": pathologist, "created_at": when - timedelta(microseconds=1)},
    ):
        refused(
            lambda origin=origin: Diagnosis.objects.create(
                case=mine, text="x", updated_by=pathologist, updated_at=when, **origin
            ),
            "diagnosis_created_by_its_first_save",
            error=IntegrityError,
        )
    assert not Diagnosis.objects.exists()
