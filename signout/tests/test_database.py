"""The database rules of assignments, whatever changes the rows: written here around the
service with queryset updates, deletes and raw creates. The database keeps the chain whole and the
history as recorded; it does not decide workflow (migrations 0001 and 0002)."""

import pytest
from django.db import DatabaseError, IntegrityError, transaction

from signout.models import Assignment
from signout.services import assign_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def first(supervisor, ready_case, pathologist):
    return assign_case(
        actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
    )


@pytest.fixture
def second(supervisor, ready_case, pathologist_two, first):
    return assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=first.pk,
        reason="Leave.",
    )


@pytest.fixture
def third_pathologist(make_user):
    return make_user("patho-three", "pathologist")


def refused(call, match=None, error=DatabaseError):
    with pytest.raises(error, match=match), transaction.atomic():
        call()


def raw(case, *, sequence, pathologist, assigned_by, replaces=None, reason=""):
    return lambda: Assignment.objects.create(
        case_id=case.pk,
        sequence=sequence,
        pathologist=pathologist,
        assigned_by=assigned_by,
        replaces=replaces,
        reason=reason,
    )


# --- Kept as recorded ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"reason": "Changed."},
        {"sequence": 7},
        {"assigned_by_id": None},
        {"pathologist_id": 1},
    ],
)
def test_an_assignment_cannot_be_changed(first, changes):
    refused(
        lambda: Assignment.objects.filter(pk=first.pk).update(**changes),
        "kept as recorded",
    )
    assert Assignment.objects.get(pk=first.pk).reason == ""


def test_the_time_and_the_case_cannot_be_changed(first, another_case):
    from django.utils import timezone

    refused(
        lambda: Assignment.objects.filter(pk=first.pk).update(assigned_at=timezone.now()),
        "kept as recorded",
    )
    refused(
        lambda: Assignment.objects.filter(pk=first.pk).update(case_id=another_case.pk),
        "kept as recorded",
    )


def test_a_saved_assignment_cannot_be_saved_again_changed(first, pathologist_two):
    first.pathologist = pathologist_two
    refused(first.save, "kept as recorded")
    assert Assignment.objects.get(pk=first.pk).pathologist_id != pathologist_two.pk


def test_a_later_assignment_cannot_be_changed_either(second, third_pathologist):
    refused(
        lambda: Assignment.objects.filter(pk=second.pk).update(reason="Rewritten."),
        "kept as recorded",
    )
    assert Assignment.objects.get(pk=second.pk).reason == "Leave."


def test_an_assignment_cannot_be_deleted(first, second):
    refused(lambda: Assignment.objects.filter(pk=second.pk).delete(), "kept as recorded")
    refused(lambda: Assignment.objects.all().delete())  # Django protects the replaced one
    refused(lambda: Assignment.objects.get(pk=first.pk).delete())
    assert Assignment.objects.count() == 2


def test_a_case_with_assignments_cannot_be_deleted(first, ready_case):
    refused(lambda: ready_case.delete(), error=DatabaseError)
    assert Assignment.objects.count() == 1


def test_an_account_named_by_an_assignment_cannot_be_deleted(first, pathologist, supervisor):
    from django.db.models import ProtectedError

    with pytest.raises(ProtectedError):
        pathologist.delete()
    with pytest.raises(ProtectedError):
        supervisor.delete()


# --- The chain ----------------------------------------------------------------------------------


def test_a_second_first_assignment_is_refused(first, ready_case, supervisor, pathologist_two):
    refused(
        raw(ready_case, sequence=1, pathologist=pathologist_two, assigned_by=supervisor),
        error=IntegrityError,
    )
    refused(
        raw(ready_case, sequence=2, pathologist=pathologist_two, assigned_by=supervisor),
        error=IntegrityError,
    )
    assert Assignment.objects.count() == 1


def test_a_later_assignment_must_replace_one(first, ready_case, supervisor, pathologist_two):
    refused(
        raw(
            ready_case,
            sequence=2,
            pathologist=pathologist_two,
            assigned_by=supervisor,
            reason="Leave.",
        ),
        error=IntegrityError,
    )


def test_a_first_assignment_cannot_replace_one(first, another_case, supervisor, pathologist_two):
    refused(
        raw(
            another_case,
            sequence=1,
            pathologist=pathologist_two,
            assigned_by=supervisor,
            replaces=first,
        ),
        error=IntegrityError,
    )


def test_a_first_assignment_takes_no_reason(another_case, supervisor, pathologist):
    refused(
        raw(
            another_case,
            sequence=1,
            pathologist=pathologist,
            assigned_by=supervisor,
            reason="Why.",
        ),
        error=IntegrityError,
    )
    assert not Assignment.objects.exists()


def test_the_assignment_replaced_must_be_of_the_same_case(
    first, another_case, supervisor, pathologist_two
):
    refused(
        raw(
            another_case,
            sequence=2,
            pathologist=pathologist_two,
            assigned_by=supervisor,
            replaces=first,
            reason="Leave.",
        ),
        "just before it",
    )
    assert Assignment.objects.count() == 1


@pytest.mark.parametrize("sequence", [3, 5, 1])
def test_the_sequence_must_follow_the_one_replaced(
    first, ready_case, supervisor, pathologist_two, sequence
):
    refused(
        raw(
            ready_case,
            sequence=sequence,
            pathologist=pathologist_two,
            assigned_by=supervisor,
            replaces=first,
            reason="Leave.",
        ),
        error=DatabaseError,
    )
    assert Assignment.objects.count() == 1


def test_a_reassignment_names_another_pathologist(first, ready_case, supervisor, pathologist):
    refused(
        raw(
            ready_case,
            sequence=2,
            pathologist=pathologist,
            assigned_by=supervisor,
            replaces=first,
            reason="Again.",
        ),
        "another pathologist",
    )
    assert Assignment.objects.count() == 1


@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
def test_a_later_assignment_needs_a_reason(first, ready_case, supervisor, pathologist_two, reason):
    refused(
        raw(
            ready_case,
            sequence=2,
            pathologist=pathologist_two,
            assigned_by=supervisor,
            replaces=first,
            reason=reason,
        ),
        error=IntegrityError,
    )
    assert Assignment.objects.count() == 1


def test_two_assignments_cannot_replace_the_same_one(
    first, second, ready_case, supervisor, third_pathologist
):
    refused(
        raw(
            ready_case,
            sequence=2,
            pathologist=third_pathologist,
            assigned_by=supervisor,
            replaces=first,
            reason="Another.",
        ),
        error=IntegrityError,
    )
    assert Assignment.objects.count() == 2


def test_a_chain_the_database_accepts(first, ready_case, supervisor, third_pathologist):
    made = raw(
        ready_case,
        sequence=2,
        pathologist=third_pathologist,
        assigned_by=supervisor,
        replaces=first,
        reason="Specialty.",
    )()
    assert made.replaces_id == first.pk and Assignment.objects.count() == 2


def test_an_assignment_cannot_replace_itself(first):
    from django.db import connection

    with pytest.raises(DatabaseError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE signout_assignment SET replaces_id = id WHERE id = %s", [first.pk]
            )


def test_workflow_is_the_services_rule_not_the_databases(
    first, ready_case, supervisor, histotechnologist
):
    """A raw write naming an account that does not hold the Pathologist role is accepted: whom a
    case may be given to is decided by the service (by design)."""
    made = raw(
        ready_case,
        sequence=2,
        pathologist=histotechnologist,
        assigned_by=histotechnologist,
        replaces=first,
        reason="Raw write.",
    )()
    assert made.pk


def test_the_first_assignment_is_unique_per_case_only(first, another_case, supervisor, pathologist):
    made = raw(another_case, sequence=1, pathologist=pathologist, assigned_by=supervisor)()
    assert made.sequence == 1 and Assignment.objects.count() == 2
