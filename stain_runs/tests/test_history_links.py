"""A slide's earlier result remains visible even when the full run cannot be opened."""

import pytest

from cases import selectors as case_selectors
from stain_runs import selectors, views

from .helpers import close, scan, start
from .test_run_pages import noted, url
from .test_selectors import _reading

pytestmark = pytest.mark.django_db


def test_run_history_links_require_access_to_the_entire_earlier_roster(
    client, supervisor, case, another_case, roster, monkeypatch
):
    slide, direct, _ = roster
    restricted = start(supervisor, *roster)
    visible = [slide, direct]
    for item in visible:
        scan(supervisor, restricted, item)
    close(supervisor, restricted, "missing")
    allowed = start(supervisor, *visible)
    for item in visible:
        scan(supervisor, allowed, item)
    close(supervisor, allowed, "unacceptable")
    current = start(supervisor, *visible)

    scope = case_selectors.case_records

    def narrowed(user):
        return scope(user).exclude(pk=another_case.pk)

    monkeypatch.setattr(case_selectors, "case_records", narrowed)
    monkeypatch.setattr(selectors, "case_records", narrowed)
    client.force_login(supervisor)
    hidden_url = url("workspace", restricted)
    assert client.get(hidden_url).status_code == 404
    assert client.get(url("workspace", allowed)).status_code == 200
    review = client.post(url("start"), {"stainer": "Example", "slide_ids": [slide.pk, direct.pk]})
    scan(supervisor, current, slide)
    for response in (
        review,
        client.get(url("workspace", current)),
        client.get(url("end", current)),
    ):
        assert response.status_code == 200 and noted(response) == {str(case.pk)}
        assert response.content.count(f"Run {restricted} · Missing".encode()) == 2
        assert f'href="{hidden_url}"'.encode() not in response.content
        assert response.content.count(f'href="{url("workspace", allowed)}"'.encode()) == 2
        assert another_case.number.encode() not in response.content
    assert b"This run" in response.content


def test_one_run_link_query_across_multiple_rows_and_prior_results(supervisor, roster):
    first, second, third = roster
    previous = []
    for items in ([first], [first, second, third]):
        pk = start(supervisor, *items)
        previous.append(pk)
        for item in items:
            scan(supervisor, pk, item)
        close(supervisor, pk, "missing")
        review = selectors.review(supervisor, stainer="Example", slide_ids=[s.pk for s in items])
        rendered, queries = _reading(views._with_run_links, supervisor, review)
        # Bench role and staff scope each read the account's groups, then one roster query.
        assert queries == 3
        assert rendered.rows[0].control.readable_run_ids == set(previous)
