"""Review round 1 (2026-12-10): the cases next to the reported ones. Every sortable header of both
lists keeps the chosen queue and turns its own sort around (A01); a stale Assign, Reassign, Take or
Take over form names the assignment its redrawn page shows, whichever change came between (A07);
both pickers tell apart two pathologists of the same name (A02). Synthetic data only."""

from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from django.urls import reverse

from signout.models import Assignment
from signout.services import assign_case, take_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures
from signout.tests.helpers import page_cases
from signout.tests.test_review_round1_interface import elements, table_on
from signout.views import LIST_COLUMNS

pytestmark = pytest.mark.django_db

SORTABLE = sorted(LIST_COLUMNS)


def header(response, grid, col):
    return next(
        th
        for th in elements(table_on(response, grid), "th")
        if dict(th.attributes).get("data-vr-col") == col
    )


def link_of(th):
    return dict(next(elements(th, "a")).attributes)["href"]


@pytest.mark.parametrize("queue", ["worklist", "unassigned"])
@pytest.mark.parametrize("col", SORTABLE)
def test_every_sortable_header_keeps_the_queue_and_turns_its_sort_around(
    client, supervisor, pathologist, ready_case, queue, col
):
    client.force_login(supervisor)
    url = reverse(f"signout:{queue}")
    chosen = {"group": "ready", "per_page": "50", "q": ready_case.number}
    if queue == "worklist":
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
        chosen["pathologist"] = str(pathologist.pk)
    grid = f"signout.{queue}"
    response = client.get(url, chosen)
    assert page_cases(response) == [ready_case.pk]
    steps = [(col, "ascending"), (f"-{col}", "descending")]
    if col == "priority":  # the lists' own order, shown at first: its header turns it round first
        assert dict(header(response, grid, col).attributes).get("aria-sort") == "ascending"
        steps.reverse()
    for expected_sort, state in steps:
        href = link_of(header(response, grid, col))
        params = parse_qs(urlsplit(href).query)
        assert {key: params.get(key) for key in chosen} == {
            key: [value] for key, value in chosen.items()
        }, href
        assert params["sort"] == [expected_sort]
        response = client.get(urljoin(url, href))
        assert page_cases(response) == [ready_case.pk], href
        assert dict(header(response, grid, col).attributes).get("aria-sort") == state


def _start(case, supervisor, pathologist):
    return assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)


@pytest.mark.parametrize("page", ["assign", "take"])
@pytest.mark.parametrize("between", ["taken_over", "reassigned", "two_changes"])
def test_a_stale_change_form_names_the_assignment_its_redrawn_page_shows(
    client, supervisor, make_user, pathologist, pathologist_two, ready_case, page, between
):
    first = _start(ready_case, supervisor, pathologist)
    third = make_user("review-neighbour-third", "pathologist")
    reader = supervisor if page == "assign" else make_user("review-neighbour-reader", "pathologist")
    client.force_login(reader)
    url = reverse(f"signout:{page}", args=[ready_case.pk])
    drawn = client.get(url).context["form"]
    data = {"seen": drawn["seen"].value(), "reason": "Coverage this week."}
    if page == "assign":
        data["pathologist"] = third.pk
    if between == "taken_over":
        latest = take_case(
            actor=pathologist_two, case_id=ready_case.pk, seen=first.pk, reason="Cover."
        )
    else:
        latest = assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=first.pk,
            reason="Rotation.",
        )
        if between == "two_changes":
            latest = take_case(
                actor=pathologist, case_id=ready_case.pk, seen=latest.pk, reason="Back again."
            )
    holder = pathologist if between == "two_changes" else pathologist_two
    response = client.post(url, data)
    assert response.status_code == 200
    assert Assignment.objects.get(case=ready_case, replaced_by__isnull=True).pk == latest.pk
    form = response.context["form"]
    assert str(form["seen"].value()) == str(latest.pk)
    assert form["reason"].value() == "Coverage this week."
    warning = " ".join(form.non_field_errors())
    assert "changed after this page was drawn" in warning
    assert holder.username in warning and holder.username in response.context["note"]
    assert warning.count("changed after this page was drawn") == 1


@pytest.mark.parametrize("route", ["signout:assign", "signout:worklist"])
def test_pickers_name_the_inactive_holder_apart_from_a_namesake(
    client, supervisor, make_user, ready_case, route
):
    """A former pathologist who still holds an open case and an active namesake: the worklist
    picker tells them apart and says which is inactive; the Assign picker offers only the active
    one."""
    gone = make_user("same-name-gone", "pathologist", first_name="Rowan", last_name="Example")
    here = make_user("same-name-here", "pathologist", first_name="Rowan", last_name="Example")
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=gone.pk, seen=None)
    gone.is_active = False
    gone.save(update_fields=["is_active"])
    client.force_login(supervisor)
    url = reverse(route, args=[ready_case.pk] if route == "signout:assign" else [])
    response = client.get(url)
    form = response.context["form" if route == "signout:assign" else "filter_form"]
    labels = {str(value): str(label) for value, label in form.fields["pathologist"].choices}
    assert labels[str(here.pk)] == "Rowan Example (same-name-here)"
    if route == "signout:worklist":
        assert labels[str(gone.pk)] == "Rowan Example (same-name-gone), inactive"
    else:
        assert str(gone.pk) not in labels
