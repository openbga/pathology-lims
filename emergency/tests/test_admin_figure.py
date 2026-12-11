"""The Administrator's dashboard figure "Emergency access uses awaiting review"
(core.admin_dashboard): the uses not yet reviewed that the reader may review, counted as the
Emergency access list shows them with Status Awaiting review, the oldest by start; on the admin
role's page alone; zero for anyone who may not review; the same number of queries for one use as
for forty. Synthetic data."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import ROLES
from emergency import selectors
from emergency.tests.test_pages import four_uses  # noqa: F401 - fixture

pytestmark = pytest.mark.django_db

KEY = "emergency_uses_awaiting_review"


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
    assert figure["url"] == f"{reverse('emergency:list')}?status=awaiting"
    assert f'href="{figure["url"]}"' in response.content.decode()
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
