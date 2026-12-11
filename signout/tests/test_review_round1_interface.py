"""Assignment interface regression checks for the 939811f review, using synthetic records."""

import json
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from django.test.html import parse_html
from django.urls import reverse

from core.page_docs import document_for_route
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures
from signout.tests.helpers import page_cases


def elements(node, tag):
    for child in node.children:
        if isinstance(child, str):
            continue
        if child.name == tag:
            yield child
        yield from elements(child, tag)


def document(response):
    assert response.status_code == 200
    return parse_html(response.content.decode())


def table_on(response, grid):
    return next(
        table
        for table in elements(document(response), "table")
        if dict(table.attributes).get("data-vr-grid") == grid
    )


def received_header(response, grid):
    return next(
        header
        for header in elements(table_on(response, grid), "th")
        if dict(header.attributes).get("data-vr-col") == "received"
    )


@pytest.mark.parametrize("queue", ["worklist", "unassigned"])
def test_sorting_received_keeps_the_chosen_queue_and_toggles_direction(
    client, supervisor, pathologist, ready_case, queue
):
    client.force_login(supervisor)
    url = reverse(f"signout:{queue}")
    filters = {"group": "ready", "per_page": "50", "q": ready_case.number}
    if queue == "worklist":
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
        filters["pathologist"] = str(pathologist.pk)

    response = client.get(url, filters)
    grid = f"signout.{queue}"
    assert page_cases(response) == [ready_case.pk]
    for sort_key, direction in (("received", "ascending"), ("-received", "descending")):
        link = next(elements(received_header(response, grid), "a"))
        href = dict(link.attributes)["href"]
        params = parse_qs(urlsplit(href).query)
        response = client.get(urljoin(url, href))
        assert {key: params.get(key) for key in filters} == {
            key: [value] for key, value in filters.items()
        }, {"destination": href, "rows_after_click": page_cases(response)}
        assert params.get("sort") == [sort_key]
        assert page_cases(response) == [ready_case.pk]
        assert dict(received_header(response, grid).attributes).get("aria-sort") == direction


@pytest.mark.parametrize("queue", ["worklist", "unassigned"])
def test_received_heading_identifies_and_reverses_an_existing_sort(
    client, supervisor, pathologist, ready_case, queue
):
    client.force_login(supervisor)
    selected = {"sort": "received"}
    if queue == "worklist":
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist, seen=None)
        selected["pathologist"] = pathologist.pk
    response = client.get(reverse("signout:" + queue), selected)
    header = received_header(response, "signout." + queue)
    href = dict(next(elements(header, "a")).attributes)["href"]
    assert (dict(header.attributes).get("aria-sort"), parse_qs(urlsplit(href).query)["sort"]) == (
        "ascending",
        ["-received"],
    )


def test_pathologist_unassigned_grid_can_initialize_and_locks_its_actions(
    client, pathologist, ready_case
):
    client.force_login(pathologist)
    response = client.get(reverse("signout:unassigned"))
    assert page_cases(response) == [ready_case.pk]
    head = next(elements(table_on(response, "signout.unassigned"), "thead"))
    headers = [dict(th.attributes) for th in elements(head, "th")]
    # grid.js requires a unique stable ID on every header before it enables Columns.
    ids = [header.get("data-vr-col") for header in headers]
    assert all(ids), ids
    assert len(ids) == len(set(ids))
    assert "data-vr-col-locked" in headers[-1]


def test_each_case_review_breadcrumb_opens_for_the_staff_reader(client, billing, ready_case):
    client.force_login(billing)
    review = document(client.get(reverse("signout:case", args=[ready_case.pk])))
    breadcrumb = next(
        nav
        for nav in elements(review, "nav")
        if dict(nav.attributes).get("aria-label") == "Breadcrumb"
    )
    for link in elements(breadcrumb, "a"):
        href = dict(link.attributes)["href"]
        assert client.get(href).status_code == 200, f"Unavailable breadcrumb destination {href}"


def test_case_help_explains_the_registered_pathologist_action(client, supervisor, ready_case):
    client.force_login(supervisor)
    page = document(client.get(reverse("cases:detail", args=[ready_case.pk])))
    review_url = reverse("signout:case", args=[ready_case.pk])
    action = next(
        link for link in elements(page, "a") if dict(link.attributes).get("href") == review_url
    )
    label = " ".join(child for child in action.children if isinstance(child, str)).strip()
    assert label
    guide = document_for_route("cases:detail")
    instructions = json.dumps([guide["tasks"], guide["good_to_know"], guide["sections"]]).casefold()
    assert label.casefold() in instructions, f"Case help omits the {label!r} action"


@pytest.mark.parametrize("action", ["assign", "take"])
def test_actions_that_need_input_open_in_the_shared_form_dialog(
    client, supervisor, pathologist, pathologist_two, ready_case, action
):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    client.force_login(supervisor if action == "assign" else pathologist_two)
    url = reverse(f"signout:{action}", args=[ready_case.pk])
    response = client.get(url, headers={"X-VR-Form": "1"})
    assert response.status_code == 200
    assert response.context["form_dialog"], f"{action} returns a full page to the dialog request"
    assert response.context["form"]["reason"].field.required


@pytest.mark.parametrize("route", ["signout:assign", "signout:worklist"])
def test_operator_can_distinguish_pathologists_who_share_a_name(
    client, supervisor, make_user, ready_case, route
):
    people = [
        make_user(login, "pathologist", first_name="Ellis", last_name="Example")
        for login in ("eeast-example", "ewest-example")
    ]
    client.force_login(supervisor)
    url = reverse(route, args=[ready_case.pk] if route == "signout:assign" else [])
    response = client.get(url)
    assert response.status_code == 200
    form = response.context["form" if route == "signout:assign" else "filter_form"]
    choices = {str(value): str(label) for value, label in form.fields["pathologist"].choices}
    labels = [choices[str(person.pk)] for person in people]
    assert len(set(labels)) == len(people), labels


def test_empty_chosen_pathologist_worklist_is_distinct_from_no_matching_cases(
    client, supervisor, pathologist
):
    client.force_login(supervisor)
    response = client.get(reverse("signout:worklist"), {"pathologist": pathologist.pk})
    assert page_cases(response) == []
    states = [
        dict(div.attributes).get("data-kind")
        for div in elements(document(response), "div")
        if "vr-empty" in dict(div.attributes).get("class", "").split()
    ]
    assert states == ["empty"], states


def test_pathologists_take_over_action_uses_the_phone_primary_action_slot(
    client, supervisor, pathologist, pathologist_two, ready_case
):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    client.force_login(pathologist_two)
    page = document(client.get(reverse("signout:case", args=[ready_case.pk])))
    actions = next(
        div
        for div in elements(page, "div")
        if "vr-page-actions" in dict(div.attributes).get("class", "").split()
    )
    target = reverse("signout:take", args=[ready_case.pk])
    link = next(
        link for link in elements(actions, "a") if dict(link.attributes).get("href") == target
    )
    assert "btn-primary" in dict(link.attributes).get("class", "").split()
