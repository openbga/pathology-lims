"""History and revocation are available even when a person can no longer connect."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from assistants.models import Activity, Connection
from clients.models import Client as Organization

from .helpers import PASSWORD, account

pytestmark = pytest.mark.django_db


@pytest.fixture
def rows(request):
    def make(username, name):
        user = account(username)
        return Connection.objects.create(
            client_name=name,
            client_id=username,
            user=user,
            tools=["whoami"],
            redirect_uri="https://reader.example/finish",
            resource="https://lab.example/mcp",
            approved_at=timezone.now() - timedelta(days=getattr(request, "param", 0)),
            expires_at=timezone.now() + timedelta(days=30),
        )

    return make("first", "Alpha reader"), make("second", "Beta reader")


def path(view, row):
    return reverse("assistants:" + view, args=(row.pk,))


def test_only_own_connections_and_ends_are_idempotent(client, rows):
    own, other = rows
    client.force_login(own.user)
    response = client.get(reverse("assistants:connections"))
    assert own.client_name in response.text and other.client_name not in response.text
    assert path("disconnect", own) in response.text
    assert client.get(reverse("assistants:all-connections")).status_code == 403
    assert client.get(path("end", other)).status_code == 403
    assert client.post(path("end", other), {"reason": "Example"}).status_code == 403
    assert client.post(path("disconnect", other)).status_code == 404
    assert client.get(path("disconnect", own)).status_code == 405
    for _ in range(2):
        assert client.post(path("disconnect", own)).url == reverse("assistants:connections")
    own.refresh_from_db()
    assert own.ended_at and own.ended_by == own.user
    assert own.end_reason == "Ended by the account holder."
    event = Activity.objects.get()
    assert event.action == Activity.Action.ENDED and event.actor == event.account == own.user


def test_a_person_can_end_a_connection_after_losing_every_role(client, rows):
    own, _ = rows
    client.force_login(own.user)
    assert client.get(reverse("assistants:connections")).status_code == 200
    assert client.post(path("disconnect", own)).status_code == 302
    own.refresh_from_db()
    assert own.ended_at


def test_a_portal_account_has_no_connection_pages(client, rows):
    organization = Organization.objects.create(name="Example clinic")
    portal = account("portal", client=organization)
    client.force_login(portal)
    assert client.get(reverse("assistants:connections")).status_code == 403
    assert client.post(path("disconnect", rows[0])).status_code == 403
    assert client.get(reverse("assistants:all-connections")).status_code == 403


def test_signed_out_requests_are_sent_to_sign_in(client, rows):
    for url in (
        reverse("assistants:connections"),
        reverse("assistants:all-connections"),
        path("end", rows[0]),
    ):
        assert client.get(url).status_code == 302
    assert client.post(path("disconnect", rows[0])).status_code == 302
    assert not Connection.objects.filter(ended_at__isnull=False).exists()


@pytest.mark.confirmation
def test_admin_needs_both_confirmation_and_reason(client, rows):
    admin, other = rows
    admin.user.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(admin.user)
    page = client.get(reverse("assistants:all-connections"), {"q": "second"})
    assert other.client_name in page.text and admin.client_name not in page.text
    url = path("end", other)
    confirmation = client.get(url)
    assert other.user.username in confirmation.text
    assert "Enter your password" in client.post(url, {"reason": "Review"}).text
    assert "This field is required" in client.post(url, {"confirm_password": PASSWORD}).text
    assert not Activity.objects.exists()
    result = client.post(url, {"reason": "Retiring this assistant", "confirm_password": PASSWORD})
    assert result.url == reverse("assistants:all-connections")
    other.refresh_from_db()
    assert other.ended_by == admin.user and other.end_reason == "Retiring this assistant"
    event = Activity.objects.get()
    assert event.actor == admin.user and event.account == other.user
    assert client.get(url).url == reverse("assistants:all-connections")


def test_admin_list_searches_by_account_and_sorts(client, rows):
    admin, other = rows
    admin.user.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(admin.user)
    page = client.get(reverse("assistants:all-connections"), {"q": other.user.username})
    assert [row.pk for row in page.context["page_obj"]] == [other.pk]
    page = client.get(reverse("assistants:all-connections"), {"sort": "assistant"})
    assert [row.pk for row in page.context["page_obj"]] == [admin.pk, other.pk]
    bad = client.get(reverse("assistants:all-connections"), {"per_page": "many"})
    assert bad.status_code == 400


@pytest.mark.parametrize("rows", [8], indirect=True)
def test_history_includes_early_idle_expiry(client, rows):
    own, _ = rows
    client.force_login(own.user)
    page = client.get(reverse("assistants:connections"))
    assert "Expired" in page.text and path("disconnect", own) not in page.text
    assert page.context["page_obj"][0].until == own.approved_at + timedelta(days=7)
