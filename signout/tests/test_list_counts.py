"""A figure that counts one of the two lists through core.lists.filtered_rows, with the list's own
filters (signout.views.LIST_FILTERS) and the list's query string, counts the rows the list shows
for the same address. Synthetic data only."""

import pytest
from django.urls import reverse

from core.lists import filtered_rows
from signout.forms import UnassignedFilter, WorklistFilter
from signout.selectors import (
    HISTOLOGY,
    READY,
    unassigned_cases,
    unassigned_rows,
    worklist_cases,
    worklist_rows,
)
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures
from signout.views import LIST_FILTERS

pytestmark = pytest.mark.django_db

QUERIES = [{}, {"group": READY}, {"group": HISTOLOGY}, {"q": "26-"}, {"q": "ZZZ"}]


@pytest.mark.parametrize("params", QUERIES)
def test_a_count_through_the_list_filters_equals_the_worklist(
    client, supervisor, pathologist, ready_case, another_case, params
):
    for case in (ready_case, another_case):
        assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    client.force_login(supervisor)
    address = {"pathologist": str(pathologist.pk), **params}
    shown = client.get(reverse("signout:worklist"), address).context["page_obj"].paginator.count
    counted = filtered_rows(
        worklist_rows(supervisor, pathologist.pk),
        address,
        form_class=WorklistFilter,
        **LIST_FILTERS,
    ).count()
    assert counted == shown
    if set(params) <= {"group"}:
        assert worklist_cases(supervisor, pathologist.pk, params.get("group")).count() == shown


@pytest.mark.parametrize("params", QUERIES)
def test_a_count_through_the_list_filters_equals_unassigned_cases(
    client, supervisor, ready_case, another_case, params
):
    client.force_login(supervisor)
    shown = client.get(reverse("signout:unassigned"), params).context["page_obj"].paginator.count
    counted = filtered_rows(
        unassigned_rows(supervisor), params, form_class=UnassignedFilter, **LIST_FILTERS
    ).count()
    assert counted == shown
    if set(params) <= {"group"}:
        assert unassigned_cases(supervisor, params.get("group")).count() == shown
