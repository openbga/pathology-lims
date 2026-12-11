"""The Administrator's dashboard figure "Emergency access uses awaiting review"
(core.admin_dashboard): the uses not yet reviewed that the reader may review (someone else's: an
administrator's own uses are another administrator's work), counted as the Emergency access list
shows them with Status Awaiting review and Used by Someone else, the oldest by start; on the admin
role's page alone; zero for anyone who may not review; the same number of queries for one use as
for forty. Synthetic data."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from accounts.roles import ROLES
from core import dashboards
from emergency import selectors, services
from emergency.tests.conftest import shown as evidence
from emergency.tests.test_pages import four_uses  # noqa: F401 - fixture

pytestmark = pytest.mark.django_db

KEY = "emergency_uses_awaiting_review"
LINK = "?status=awaiting&used_by=others"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def figures(client, user, **params):
    client.force_login(user)
    response = client.get(reverse("dashboard"), params)
    assert response.status_code == 200
    return {figure["key"]: figure for figure in response.context["figures"]}, response


def test_the_figure_counts_what_the_list_awaiting_shows(client, reviewer, four_uses):  # noqa: F811
    shown, response = figures(client, reviewer)
    figure = shown[KEY]
    waiting = list(selectors.awaiting_review(reviewer))
    assert figure["count"] == len(waiting) == 3
    assert figure["oldest_at"] == four_uses["over"].started_at
    assert figure["url"] == f"{reverse('emergency:list')}{LINK}"
    assert f'href="{escape(figure["url"])}"' in response.content.decode()
    listed = client.get(figure["url"])
    assert listed.status_code == 200
    assert listed.context["page_obj"].paginator.count == figure["count"]
    body = response.content.decode()
    for use in four_uses.values():
        assert use.user.username not in body  # counts only, no person


@pytest.mark.parametrize("role", ROLES)
def test_the_figure_is_on_the_administrators_page_only(client, make_user, role):
    shown, _ = figures(client, make_user(f"emf-{role}", role))
    assert (KEY in shown) == (role == "admin")


def test_a_reader_who_asks_for_the_admin_page_without_the_role_does_not_get_it(client, make_user):
    shown, response = figures(client, make_user("emf-super", "supervisor"), role="admin")
    assert response.context["role"] == "supervisor" and KEY not in shown


def test_nothing_waiting_reads_zero(client, reviewer, lab_settings):
    shown, _ = figures(client, reviewer)
    assert shown[KEY]["count"] == 0 and shown[KEY]["oldest_at"] is None


def test_the_admin_page_runs_as_many_queries_for_one_use_as_for_forty(
    client, reviewer, grant_emergency, make_user, make_use, a_case, lab_settings
):
    user = grant_emergency(make_user("emf-night", "cytotechnologist"))
    client.force_login(reviewer)

    def queries():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        return len(captured.captured_queries), response

    make_use(user, a_case, over=True, started_ago=timedelta(hours=2))
    one, _ = queries()
    for hours in range(3, 42):
        make_use(user, a_case, over=True, started_ago=timedelta(hours=hours))
    forty, response = queries()
    assert one == forty
    shown = {figure["key"]: figure for figure in response.context["figures"]}
    assert shown[KEY]["count"] == 40


def listed(client, figure):
    """The pks the figure's link lists, and how many it says it has."""
    page = client.get(figure["url"])
    assert page.status_code == 200
    return {row["pk"] for row in page.context["page_obj"]}, page.context["page_obj"].paginator.count


STATES = ("in-force", "ended-by-person", "time-limit", "authority-lost", "reviewed")


def _in_state(use, state, *, owner, reviewer):
    """Bring `use` (in force, or past its limit for time-limit and reviewed) to `state`."""
    if state == "ended-by-person":
        services.end(actor=owner, use_id=use.pk)
    elif state == "authority-lost":
        owner.user_permissions.clear()
    elif state == "reviewed":
        services.record_review(
            actor=reviewer,
            use_id=use.pk,
            shown=evidence(use, reviewer),
            outcome="appropriate",
            note="Invented review.",
        )
    return use


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("whose", ("own only", "own and a colleague's", "colleagues' only"))
def test_an_administrators_own_uses_are_not_their_work(
    client, make_user, grant_emergency, make_use, a_case, lab_settings, state, whose
):
    """For an administrator who used emergency access: the figure and its list hold the uses of
    others awaiting review, never their own, in every state of a use; the oldest is the oldest of
    those. Another administrator, who reviews the uses, counts them all."""
    me = grant_emergency(make_user("emf-me", "admin"))
    colleague = grant_emergency(make_user("emf-colleague", "admin"))
    other_reviewer = make_user("emf-other-reviewer", "admin")
    tech = grant_emergency(make_user("emf-tech", "histotechnologist"))
    ended = state in ("time-limit", "reviewed")
    made = {}
    if whose != "colleagues' only":
        use = make_use(me, a_case, over=ended, started_ago=timedelta(hours=5) if ended else None)
        made["mine"] = _in_state(use, state, owner=me, reviewer=other_reviewer)
    if whose != "own only":
        use = make_use(
            colleague, a_case, over=ended, started_ago=timedelta(hours=3) if ended else None
        )
        made["colleague"] = _in_state(use, state, owner=colleague, reviewer=other_reviewer)
        # A colleague's use that waits whatever the state above: ended at its limit, unreviewed.
        made["waiting"] = make_use(tech, a_case, over=True, started_ago=timedelta(hours=2))

    def expected(reader):
        waiting = [
            use
            for name, use in made.items()
            if use.user_id != reader.pk and (name == "waiting" or state != "reviewed")
        ]
        return {use.pk for use in waiting}, min((use.started_at for use in waiting), default=None)

    for reader in (me, other_reviewer):
        shown_figures, _ = figures(client, reader)
        figure = shown_figures[KEY]
        pks, count = listed(client, figure)
        want, oldest = expected(reader)
        assert (figure["count"], count, pks, figure["oldest_at"]) == (
            len(want),
            len(want),
            want,
            oldest,
        )


def test_used_by_someone_else_leaves_out_only_the_readers_own_uses(
    client, make_user, grant_emergency, make_use, a_case, lab_settings
):
    me = grant_emergency(make_user("emf-me", "admin"))
    mine = make_use(me, a_case, over=True)
    theirs = make_use(
        grant_emergency(make_user("emf-tech", "histotechnologist")), a_case, over=True
    )
    client.force_login(me)
    base = reverse("emergency:list")
    everyone = client.get(f"{base}?status=awaiting")
    assert {row["pk"] for row in everyone.context["page_obj"]} == {mine.pk, theirs.pk}
    others = client.get(f"{base}{LINK}")
    assert {row["pk"] for row in others.context["page_obj"]} == {theirs.pk}
    assert "Someone else" in str(others.context["active_filters"])


def test_demonstration_uses_are_counted_as_the_list_marks_them(
    client, reviewer, user_with_emergency, make_use, a_case, lab_settings
):
    demo = make_use(user_with_emergency, a_case, over=True, is_demonstration=True)
    make_use(user_with_emergency, a_case, over=True, started_ago=timedelta(hours=1))
    shown, response = figures(client, reviewer)
    figure = shown[KEY]
    page = client.get(figure["url"])
    marked = [row["pk"] for row in page.context["page_obj"] if row["is_demonstration"]]
    assert (figure["count"], figure["demonstration"], marked) == (2, 1, [demo.pk])
    tile = response.content.decode().split(f'data-figure="{KEY}"', 1)[1].split("</a>", 1)[0]
    assert "1 demonstration record" in tile


def _help():
    return json.loads((Path(settings.BASE_DIR) / "docs/pages/core/dashboard.json").read_text())


def test_the_help_files_the_figure_under_its_live_section_and_allows_its_oldest(
    client, reviewer, user_with_emergency, make_use, a_case, lab_settings
):
    make_use(user_with_emergency, a_case, over=True)
    _, response = figures(client, reviewer)
    live = next(
        section["label"]
        for section in response.context["sections"]
        if any(figure["key"] == KEY for figure in section["figures"])
    )
    label = next(figure["label"] for figure in response.context["figures"] if figure["key"] == KEY)
    filed = [
        section["title"]
        for section in _help()["sections"]
        if any(item["label"] == label for item in section.get("items", []))
    ]
    assert filed == [live] == ["Work"]
    assert "Oldest started" in response.content.decode()
    summary = next(s for s in _help()["sections"] if s["title"] == "Sections and figures")
    administrator = next(p for p in summary["paragraphs"] if "Figures for the Administrator" in p)
    assert "Emergency access uses awaiting review also shows its oldest start" in administrator


def test_the_figure_is_one_query_once_the_page_has_read_the_roles(
    client, reviewer, user_with_emergency, make_use, a_case, lab_settings, monkeypatch
):
    registered = next(f for f in dashboards.figures_for("admin") if f.key == KEY)
    measured = []

    def measure(reading):
        with CaptureQueriesContext(connection) as captured:
            values = registered.values(reading)
        measured.append(len(captured.captured_queries))
        return values

    monkeypatch.setitem(dashboards._FIGURES, KEY, replace(registered, values=measure))
    make_use(user_with_emergency, a_case, over=True)
    shown, _ = figures(client, reviewer)
    assert shown[KEY]["count"] == 1 and measured == [1]
