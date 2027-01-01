"""Orders that wait for a case: which are late by the laboratory's limit, the dashboard figure and
the list it opens, and what staff see while no limit is set."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import day_start, laboratory_date, laboratory_zone
from cases.models import Case
from cases.tests.test_correction_services import cancel
from core import lab_profile
from portal_orders import linking

from .conftest import PATIENT_TEXT, REFERENCE
from .test_accession import accession as accession
from .test_accession import catalog as catalog
from .test_accession import page
from .test_accession import patient as patient
from .test_closing import close as close
from .test_closing import keeper as keeper
from .test_closing import main
from .test_closing import reopen as reopen
from .test_linking import join as join
from .test_linking import plain as plain

pytestmark = pytest.mark.django_db
LIST = reverse("portal_orders:list")
LATE = "portal_orders_past_limit"
PILL = "Past limit"


@pytest.fixture
def limit(lab, make_user):
    """Set or clear the limit as an administrator does."""
    admin = make_user("limits", "admin")

    def save(days):
        lab_profile.save_portal_order_limit(actor=admin, days=days, reason="Invented policy.")

    return save


@pytest.fixture
def collected(submit):
    """An order collected this many days ago by the laboratory's calendar."""

    def make(days, **changes):
        day = laboratory_date(timezone.now()) - timedelta(days=days)
        return submit(collected_on=day, **changes)

    return make


def figure(client, **query):
    response = client.get(reverse("dashboard"), query)
    assert response.status_code == 200 and not response.context["failed"]
    return {item["key"]: item for item in response.context["figures"]}.get(LATE)


def numbers(browser, url=LIST, **query):
    response = browser.get(url, query) if query else browser.get(url)
    assert response.status_code == 200
    return [order.number for order in response.context["page_obj"]]


def late(client):
    """The orders the figure counts, which must be those of the list it opens."""
    item = figure(client)
    found = numbers(client, item["url"])
    assert item["count"] == len(found)
    return found


def test_an_order_is_late_only_after_the_last_day_of_the_limit(client, keeper, collected, limit):
    limit(7)
    client.force_login(keeper)
    fresh, last_day, first_late, oldest = map(collected, (0, 7, 8, 30))
    assert late(client) == [oldest.number, first_late.number]
    item = figure(client)
    assert item["oldest_at"] == day_start(oldest.collected_on) and item["waited"] == "30 days"
    assert item["oldest_text"] == oldest.collected_on.isoformat()
    assert item["setting"] == "7 days" and item["ahead"] is None
    rows = {
        order.number: (order.days_waiting, order.is_late)
        for order in client.get(LIST).context["page_obj"]
    }
    assert rows == {
        fresh.number: (0, False),
        last_day.number: (7, False),
        first_late.number: (8, True),
        oldest.number: (30, True),
    }
    drawn = main(client.get(LIST))
    assert drawn.count(PILL) == 2 and "7 days since collection" in drawn
    # A change applies at once to every order that waits.
    limit(6)
    assert late(client) == [oldest.number, first_late.number, last_day.number]
    limit(30)
    assert late(client) == [] and figure(client)["oldest_at"] is None


def test_an_order_leaves_when_it_has_a_case_or_is_closed_and_counts_again_afterwards(
    client, keeper, viewer, submit, limit, accession, plain, join, close, reopen
):
    limit(1)
    client.force_login(keeper)
    order = submit()
    collected_on = order.collected_on
    assert late(client) == [order.number]

    def gone():
        drawn = main(client.get(page("detail", order)))
        assert "since collection" not in drawn and PILL not in drawn
        assert late(client) == []

    def back():
        assert late(client) == [order.number]
        assert figure(client)["oldest_at"] == day_start(collected_on)
        assert PILL in main(client.get(page("detail", order)))

    case = accession(order)
    gone()
    cancel(viewer, Case.objects.get(pk=case.pk))
    back()
    join(order, plain())
    gone()
    linking.unlink_case(
        actor=viewer,
        order_id=order.pk,
        seen=linking.removable(linking.links_of(order)).pk,
        reason="Another case.",
    )
    back()
    closing = close(order)
    gone()
    reopen(closing)
    back()


def test_without_a_limit_no_order_is_late_and_a_saved_address_says_so(
    client, keeper, collected, limit
):
    order = collected(40)
    client.force_login(keeper)
    home = client.get(reverse("dashboard"))
    assert LATE not in {item["key"] for item in home.context["figures"]}
    assert "Days before a portal order counts as late on Laboratory profile" in " ".join(
        home.content.decode().split()
    )
    listed = client.get(LIST)
    drawn = main(listed)
    assert "40 days since collection" in drawn and PILL not in drawn
    assert 'name="limit"' not in drawn and "The limit for an order" not in drawn
    assert PILL not in main(client.get(page("detail", order)))
    asked = client.get(LIST, {"limit": "over"})
    assert asked.context["page_obj"].paginator.count == 0
    assert "has not set a limit for portal orders" in asked.content.decode()
    assert numbers(client, case="none") == [order.number]
    limit(5)
    assert late(client) == [order.number]
    offered = main(client.get(LIST))
    assert 'name="limit"' in offered
    assert "The limit for an order without a case is 5 days from collection." in offered
    limit(None)
    assert figure(client) is None and numbers(client, limit="over") == []


def test_the_filter_works_with_the_others(client, keeper, collected, close, limit, hospital):
    limit(3)
    client.force_login(keeper)
    old, closed = collected(9), collected(9)
    collected(1)
    close(closed)
    client_pk, today = old.client_id, laboratory_date(timezone.now())
    assert numbers(client, limit="over", client=client_pk) == [old.number]
    assert numbers(client, limit="over", client=hospital.pk) == []
    assert numbers(client, limit="over", case="none") == [old.number]
    assert numbers(client, limit="over", case="closed") == []
    assert numbers(client, limit="over", submitted_from=today, q=old.number) == [old.number]
    assert numbers(client, limit="over", submitted_to=today - timedelta(days=1)) == []
    assert numbers(client, limit="later") == []


def test_the_day_is_the_laboratorys(client, keeper, submit, limit, settings):
    settings.TIME_ZONE = "America/New_York"
    limit(1)
    client.force_login(keeper)
    order = submit(collected_on=date(2026, 3, 7))
    # 2026-03-08 is a 23-hour day there. Just before midnight it is still the last day.
    for at, count in (
        (datetime(2026, 3, 8, 23, 59, tzinfo=laboratory_zone()), 0),
        (datetime(2026, 3, 9, 0, 1, tzinfo=laboratory_zone()), 1),
    ):
        clock = SimpleNamespace(
            now=lambda at=at: at.astimezone(UTC),
            localtime=timezone.localtime,
            override=timezone.override,
        )
        with (
            timezone.override("Asia/Tokyo"),
            patch("core.views.timezone", clock),
            patch("portal_orders.views.timezone", clock),
        ):
            assert len(late(client)) == count
            shown = main(client.get(page("detail", order)))
            assert f"{count + 1} day" in shown and (PILL in shown) is bool(count)


@pytest.mark.parametrize("role", ["supervisor", "client_services", "admin"])
def test_who_sees_the_figure_and_the_list(client, make_user, collected, limit, role):
    limit(2)
    order = collected(3)
    client.force_login(make_user("reader", role))
    shown = client.get(LIST, {"limit": "over"})
    assert [row.number for row in shown.context["page_obj"]] == [order.number]
    for answer in (shown, client.get(page("detail", order))):
        drawn = main(answer)
        assert PILL in drawn
        assert not any(text in drawn for text in (*PATIENT_TEXT, REFERENCE))
    if role == "supervisor":
        assert figure(client) is None
    else:
        home = client.get(reverse("dashboard"), {"role": "client_services"}).content.decode()
        assert figure(client, role="client_services")["count"] == 1
        assert not any(text in home for text in (*PATIENT_TEXT, REFERENCE, order.number))


@pytest.mark.parametrize("role", ["histotechnologist", "pathologist", "billing"])
def test_other_staff_reach_neither(client, make_user, collected, limit, role):
    limit(2)
    collected(3)
    client.force_login(make_user("other", role))
    assert client.get(LIST, {"limit": "over"}).status_code == 403
    assert figure(client) is None


def test_the_practice_sees_nothing_of_it(client, orderer, collected, limit):
    limit(2)
    order = collected(3)
    client.force_login(orderer)
    for address in (reverse("portal:orders"), reverse("portal:order", args=[order.number])):
        drawn = main(client.get(address))
        assert "Not accessioned" in drawn
        assert PILL not in drawn and "since collection" not in drawn


def test_demonstration_orders_are_counted_and_marked(client, keeper, collected, limit):
    limit(2)
    collected(3)
    collected(4, demonstration=True)
    client.force_login(keeper)
    item = figure(client)
    assert (item["count"], item["demonstration"]) == (2, 1)


def test_the_figure_takes_the_same_queries_for_one_order_or_many(
    client, keeper, collected, close, limit
):
    limit(2)
    client.force_login(keeper)
    collected(5)
    figure(client)

    def count():
        with CaptureQueriesContext(
            connection,
        ) as captured:
            figure(client)
        return len(captured)

    one = count()
    for _ in range(6):
        collected(5)
    close(collected(6))
    assert count() == one
