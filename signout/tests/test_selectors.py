"""The reads of the worklist, the unassigned list and a case's assignments: groups, counts that
agree with the pages, the queue's order, a pathologist who can no longer take cases, the reader's
gate and a query budget. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import Priority
from signout.selectors import (
    HISTOLOGY,
    INACTIVE,
    NOT_ASSIGNED,
    NOT_PATHOLOGIST,
    READY,
    assignment_history,
    current_assignment,
    pathologists,
    present_rows,
    unassigned_cases,
    unassigned_rows,
    worklist_cases,
    worklist_pathologists,
    worklist_rows,
)
from signout.services import assign_case, take_case
from signout.tests.helpers import more_cases, ready_cases

pytestmark = pytest.mark.django_db


def ids(queryset):
    return set(queryset.values_list("pk", flat=True))


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal-sel", client=clinic)


@pytest.fixture
def both(supervisor, pathologist, ready_case, another_case):
    """`ready_case` (Ready for review) and `another_case` (Accessioned), both with `pathologist`."""
    one = assign_case(
        actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
    )
    two = assign_case(
        actor=supervisor, case_id=another_case.pk, pathologist=pathologist.pk, seen=None
    )
    return one, two


def deactivate(user):
    user.is_active = False
    user.save()


def reassign(actor, case, assignment, to, reason="Leave."):
    return assign_case(
        actor=actor, case_id=case.pk, pathologist=to.pk, seen=assignment.pk, reason=reason
    )


# --- Groups -------------------------------------------------------------------------------------


def test_cases_group_into_ready_and_histology(
    supervisor, pathologist, ready_case, another_case, both
):
    everything = {ready_case.pk, another_case.pk}
    assert ids(worklist_cases(supervisor, pathologist.pk)) == everything
    assert ids(worklist_cases(supervisor, pathologist.pk, READY)) == {ready_case.pk}
    assert ids(worklist_cases(supervisor, pathologist.pk, HISTOLOGY)) == {another_case.pk}
    assert ids(unassigned_cases(supervisor)) == set()


def test_unassigned_cases_group_the_same_way(supervisor, ready_case, another_case):
    assert ids(unassigned_cases(supervisor)) == {ready_case.pk, another_case.pk}
    assert ids(unassigned_cases(supervisor, READY)) == {ready_case.pk}
    assert ids(unassigned_cases(supervisor, HISTOLOGY)) == {another_case.pk}


def test_accessioned_counts_as_histology(supervisor, another_case):
    assert another_case in unassigned_cases(supervisor, HISTOLOGY)
    row = unassigned_rows(supervisor, HISTOLOGY).get()
    assert row["status"] == "accessioned" and row["group_rank"] == 1


def test_an_unknown_group_is_refused(supervisor, pathologist):
    with pytest.raises(ValueError):
        worklist_cases(supervisor, pathologist.pk, "later")
    with pytest.raises(ValueError):
        unassigned_cases(supervisor, "later")


def test_another_pathologists_cases_are_not_on_my_worklist(
    supervisor, pathologist, pathologist_two, ready_case, both
):
    assert not worklist_cases(supervisor, pathologist_two.pk).exists()
    assert not worklist_cases(supervisor, 0).exists()


@pytest.mark.parametrize("group", [None, READY, HISTOLOGY])
def test_counts_equal_the_pages(
    client, supervisor, pathologist, ready_case, another_case, both, group
):
    client.force_login(supervisor)
    query = f"?pathologist={pathologist.pk}" + (f"&group={group}" if group else "")
    page = client.get(reverse("signout:worklist") + query)
    assert page.status_code == 200
    assert (
        page.context["page_obj"].paginator.count
        == worklist_cases(supervisor, pathologist.pk, group).count()
    )
    page = client.get(reverse("signout:unassigned") + (f"?group={group}" if group else ""))
    assert page.context["page_obj"].paginator.count == unassigned_cases(supervisor, group).count()


@pytest.mark.parametrize("group", [None, READY, HISTOLOGY])
def test_counts_equal_the_pages_for_unassigned_cases(
    client, supervisor, ready_case, another_case, group
):
    client.force_login(supervisor)
    page = client.get(reverse("signout:unassigned") + (f"?group={group}" if group else ""))
    assert page.context["page_obj"].paginator.count == unassigned_cases(supervisor, group).count()
    assert page.context["page_obj"].paginator.count == (2 if group is None else 1)


# --- Order --------------------------------------------------------------------------------------


def test_the_queue_is_ready_first_then_priority_then_receipt(
    supervisor, assistant, accessioner, accession_args, punch, formalin, routine, ready_case
):
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=5)
    kwargs = {
        "accessioner": accessioner,
        "accession_args": accession_args,
        "punch": punch,
        "formalin": formalin,
    }
    old_routine = ready_cases(1, grosser=assistant, hours=9, **kwargs)[0]
    urgent_ready = ready_cases(1, grosser=assistant, hours=5, priority=urgent, **kwargs)[0]
    urgent_histology = more_cases(1, hours=20, priority=urgent, **kwargs)[0]
    old_histology = more_cases(1, hours=30, **kwargs)[0]
    rows = list(unassigned_rows(supervisor).order_by("queue_rank"))
    assert [row["case_pk"] for row in rows] == [
        urgent_ready.pk,  # ready, the priority that comes first
        old_routine.pk,  # ready, routine, received before ready_case
        ready_case.pk,
        urgent_histology.pk,  # in histology, by priority
        old_histology.pk,
    ]
    assert [row["queue_rank"] for row in rows] == [1, 2, 3, 4, 5]
    assert [row["group_rank"] for row in rows] == [0, 0, 0, 1, 1]


# --- A pathologist who can no longer take cases -------------------------------------------------


def test_a_deactivated_pathologist_keeps_the_case_and_it_is_unassigned(
    supervisor, pathologist, ready_case, another_case, both
):
    assert not unassigned_cases(supervisor).exists()
    deactivate(pathologist)
    assert ids(worklist_cases(supervisor, pathologist.pk)) == {ready_case.pk, another_case.pk}
    assert ids(unassigned_cases(supervisor)) == {ready_case.pk, another_case.pk}
    shown = {row["case_pk"]: row for row in present_rows(unassigned_rows(supervisor))}
    assert {row["needs"] for row in shown.values()} == {INACTIVE}
    assert shown[ready_case.pk]["pathologist"] == "patho"
    on_worklist = present_rows(worklist_rows(supervisor, pathologist.pk))
    assert {row["needs"] for row in on_worklist} == {INACTIVE}


def test_a_pathologist_without_the_role_is_marked_so(
    supervisor, pathologist, ready_case, another_case, both
):
    pathologist.groups.remove(Group.objects.get(name="pathologist"))
    assert ids(worklist_cases(supervisor, pathologist.pk)) == {ready_case.pk, another_case.pk}
    assert ids(unassigned_cases(supervisor)) == {ready_case.pk, another_case.pk}
    assert {row["needs"] for row in present_rows(unassigned_rows(supervisor))} == {NOT_PATHOLOGIST}


def test_a_pathologist_with_the_role_has_no_need_marked(supervisor, pathologist, both):
    assert {row["needs"] for row in present_rows(worklist_rows(supervisor, pathologist.pk))} == {""}


def test_an_unassigned_case_is_marked_so(supervisor, ready_case):
    (row,) = present_rows(unassigned_rows(supervisor))
    assert row["needs"] == NOT_ASSIGNED and row["pathologist"] == ""
    assert row["group"] == READY and row["status_label"] == "Ready for review"
    assert row["case_pk_text"] == str(ready_case.pk) and row["case_number"] == ready_case.number
    assert row["part_count"] == 2 and row["days"] >= 0


def test_reassigning_removes_the_case_from_the_unassigned_list(
    supervisor, pathologist, pathologist_two, ready_case, both
):
    deactivate(pathologist)
    assert ready_case in unassigned_cases(supervisor)
    reassign(supervisor, ready_case, both[0], pathologist_two)
    assert ready_case not in unassigned_cases(supervisor)
    assert ready_case in worklist_cases(supervisor, pathologist_two.pk)
    assert ready_case not in worklist_cases(supervisor, pathologist.pk)


def test_a_taken_case_leaves_the_unassigned_list(pathologist, supervisor, ready_case):
    take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    assert ready_case not in unassigned_cases(supervisor)
    assert ready_case in worklist_cases(supervisor, pathologist.pk)


# --- Accounts and the history -------------------------------------------------------------------


def test_pathologists_are_active_staff_holding_the_role(
    make_user, clinic, supervisor, pathologist, pathologist_two
):
    make_user("admin-sel", "admin")
    off = make_user("patho-off", "pathologist", is_active=False)
    portal_patho = make_user("patho-portal", "pathologist", client=clinic)
    both_roles = make_user("patho-both", "pathologist", "supervisor")
    found = ids(pathologists())
    assert found == {pathologist.pk, pathologist_two.pk, both_roles.pk}
    assert off.pk not in found and portal_patho.pk not in found
    assert pathologists().count() == 3  # one row each, whatever their other roles


def test_worklist_pathologists_include_a_current_pathologist_who_left(
    supervisor, pathologist, pathologist_two, ready_case, both
):
    assert ids(worklist_pathologists()) == {pathologist.pk, pathologist_two.pk}
    deactivate(pathologist)
    assert pathologist.pk in ids(worklist_pathologists())
    reassign(supervisor, ready_case, both[0], pathologist_two)
    # Still the current pathologist of the other case.
    assert pathologist.pk in ids(worklist_pathologists())
    reassign(supervisor, both[1].case, both[1], pathologist_two)
    assert pathologist.pk not in ids(worklist_pathologists())


def test_assignment_history_lists_the_chain_oldest_first(
    supervisor, pathologist, pathologist_two, ready_case, both
):
    second = reassign(supervisor, ready_case, both[0], pathologist_two, "Specialty.")
    deactivate(pathologist)
    history = assignment_history(supervisor, ready_case.pk)
    assert [row.sequence for row in history] == [1, 2]
    assert [row.current for row in history] == [False, True]
    assert [row.pathologist_pk for row in history] == [pathologist.pk, pathologist_two.pk]
    assert [row.pathologist_able for row in history] == [False, True]
    assert [row.pathologist_active for row in history] == [False, True]
    assert history[1].reason == "Specialty." and history[1].assigned_by == "super"
    assert not history[0].taken
    assert current_assignment(supervisor, ready_case.pk).pk == second.pk


def test_history_of_a_case_with_none_is_empty(supervisor, ready_case):
    assert assignment_history(supervisor, ready_case.pk) == []
    assert current_assignment(supervisor, ready_case.pk) is None
    assert assignment_history(supervisor, 987654) == []


def test_a_taken_assignment_says_so(pathologist, supervisor, ready_case):
    take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    assert current_assignment(supervisor, ready_case.pk).taken


# --- The reader's gate --------------------------------------------------------------------------


def test_a_portal_account_is_refused(portal, pathologist, ready_case):
    for call in (
        lambda: worklist_cases(portal, pathologist.pk),
        lambda: unassigned_cases(portal),
        lambda: worklist_rows(portal, pathologist.pk),
        lambda: unassigned_rows(portal),
        lambda: assignment_history(portal, ready_case.pk),
    ):
        with pytest.raises(PermissionDenied):
            call()


def test_an_account_without_a_role_is_refused(make_user, pathologist, ready_case):
    nobody = make_user("nobody")
    for call in (
        lambda: worklist_cases(nobody, pathologist.pk),
        lambda: unassigned_cases(nobody),
        lambda: assignment_history(nobody, ready_case.pk),
    ):
        with pytest.raises(PermissionDenied):
            call()


# --- Query budget -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["signout:unassigned", "signout:worklist"])
def test_a_list_page_runs_the_same_queries_for_any_number_of_rows(
    client, name, supervisor, pathologist, accessioner, accession_args, punch, formalin
):
    kwargs = {
        "accessioner": accessioner,
        "accession_args": accession_args,
        "punch": punch,
        "formalin": formalin,
    }
    client.force_login(supervisor)
    url = reverse(name) + f"?pathologist={pathologist.pk}"

    def draw():
        with CaptureQueriesContext(connection) as queries:
            response = client.get(url)
        assert response.status_code == 200
        return response, len(queries)

    def stock(cases):
        if name == "signout:worklist":
            for case in cases:
                assign_case(
                    actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None
                )

    stock(more_cases(3, **kwargs))
    draw()  # the first answer of a session reads and caches what later ones find ready
    small, small_count = draw()
    assert small.context["page_obj"].paginator.count == 3
    stock(more_cases(27, hours=4, **kwargs))
    large, large_count = draw()
    assert large.context["page_obj"].paginator.count == 30
    assert len(large.context["page_obj"]) == 25  # one page of a longer list
    assert large_count == small_count
    assert large_count <= 30
