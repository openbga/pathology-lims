"""The Assistants tab shows the content-free assistant activity to access reviewers only."""

import hashlib
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from access_review.models import WorkspaceVisit
from assistants.models import Activity, Connection, Credential
from clients.models import Client as Organization
from core.models import AccessRecord

pytestmark = pytest.mark.django_db

SECRET = "synthetic-secret-access-token-value-0123456789"


PATH = reverse("access_review:assistants")


def get(client, **params):
    return client.get(PATH, params)


@pytest.fixture
def connection(supervisor):
    row = Connection.objects.create(
        user=supervisor,
        client_id="example-reader",
        client_name="Example reader",
        redirect_uri="https://assistant.example/return",
        resource="https://lab.example/mcp",
        tools=["whoami"],
        expires_at=timezone.now() + timedelta(days=30),
    )
    Credential.objects.create(
        connection=row,
        kind=Credential.Kind.ACCESS,
        digest=hashlib.sha256(SECRET.encode()).hexdigest(),
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    return row


def entry(account=None, *, action="call", outcome="allowed", days_ago=0, **extra):
    return Activity.objects.create(
        account=account,
        actor=account,
        action=action,
        outcome=outcome,
        occurred_at=timezone.now() - timedelta(days=days_ago),
        **extra,
    )


def shown(response):
    return [row.pk for row in response.context["page_obj"]]


def test_a_person_without_the_review_capability_is_refused(
    client, supervisor, histotechnologist, make_user, review_grant
):
    entry(supervisor)
    portal = make_user("portal", client=Organization.objects.create(name="Example Clinic"))
    portal.user_permissions.add(review_grant)
    assert client.get(PATH).status_code == 302
    for account in (supervisor, histotechnologist, portal):
        client.force_login(account)
        assert client.get(PATH).status_code == 403
    nobody = make_user("unassigned")
    nobody.user_permissions.add(review_grant)
    client.force_login(nobody)
    assert client.get(PATH).status_code == 403
    assert not WorkspaceVisit.objects.exists()
    assert not AccessRecord.objects.exists()


def test_it_lists_entries_newest_first_with_the_columns_the_help_names(
    client, reader, supervisor, connection
):
    first = entry(supervisor, action="approval", days_ago=3, connection=connection)
    second = entry(
        supervisor,
        connection=connection,
        client_name="Example reader",
        operation="whoami",
        request_ref="req-synthetic-1",
    )
    anonymous = entry(None, outcome="denied", days_ago=1)
    client.force_login(reader)
    response = get(client)
    assert response.status_code == 200
    assert shown(response) == [second.pk, anonymous.pk, first.pk]
    body = response.content.decode()
    for text in (
        "Assistant activity",
        supervisor.username,
        "Example reader",
        "whoami",
        "req-synthetic-1",
        "Assistant request",
        "Connection approved",
        "Unknown",
    ):
        assert text in body
    assert "no-store" in response["Cache-Control"]


def test_a_list_lookup_shows_its_rows_returned_and_never_the_answer(
    client, reader, supervisor, connection
):
    entry(
        supervisor,
        connection=connection,
        operation="list_stains",
        row_count=2,
        classes=["setup"],
    )
    entry(supervisor, connection=connection, operation="list_fixatives", row_count=1)
    entry(supervisor, connection=connection, operation="whoami", classes=["account"])
    client.force_login(reader)
    body = get(client).content.decode()
    assert "list_stains" in body
    assert re.findall(r"\d+ rows?(?=</span>)", body) == ["1 row", "2 rows"]


def test_it_says_when_there_is_nothing_to_show(client, reader):
    client.force_login(reader)
    response = get(client)
    assert response.status_code == 200 and not shown(response)
    assert "No assistant activity" in response.content.decode()
    visit = WorkspaceVisit.objects.get()
    assert visit.rows == 0 and visit.page == "assistants"


def test_a_different_actor_is_named_when_it_is_not_the_account(
    client, reader, supervisor, connection
):
    Activity.objects.create(
        account=supervisor, actor=reader, action="ended", outcome="allowed", connection=connection
    )
    client.force_login(reader)
    assert f"by {reader.username}" in get(client).content.decode()


def test_it_filters_by_person_event_outcome_and_date(client, reader, supervisor, pathologist):
    mine = entry(supervisor, action="approval", days_ago=10)
    theirs = entry(pathologist, action="token", days_ago=10)
    limited = entry(supervisor, outcome="limited", days_ago=2)
    refused = entry(supervisor, action="refusal", outcome="denied", days_ago=2)
    recent = entry(pathologist, days_ago=1)
    client.force_login(reader)
    everything = {mine.pk, theirs.pk, limited.pk, refused.pk, recent.pk}
    assert set(shown(get(client))) == everything
    assert set(shown(get(client, person=supervisor.pk))) == {mine.pk, limited.pk, refused.pk}
    assert shown(get(client, person=pathologist.pk, action="token")) == [theirs.pk]
    assert shown(get(client, action="approval")) == [mine.pk]
    assert shown(get(client, outcome="limited")) == [limited.pk]
    assert set(shown(get(client, outcome="denied"))) == {refused.pk}
    assert shown(get(client, person=supervisor.pk, action="call", outcome="allowed")) == []
    since = (timezone.now() - timedelta(days=5)).date().isoformat()
    until = (timezone.now() - timedelta(days=5)).date().isoformat()
    assert set(shown(get(client, date_from=since))) == {limited.pk, refused.pk, recent.pk}
    assert set(shown(get(client, date_to=until))) == {mine.pk, theirs.pk}
    assert shown(get(client, date_from=since, person=pathologist.pk)) == [recent.pk]
    assert get(client, date_from=since).context["active_filters"]


@pytest.mark.parametrize(
    "query",
    [
        "person=999999",
        "action=other",
        "outcome=other",
        "date_from=2026-02-03&date_to=2026-02-02",
        "date_from=notadate",
        "other=a",
        "q=text",
        "sort=other",
        "action=call&action=token",
    ],
)
def test_bad_filters_never_broaden_the_selection(client, reader, supervisor, query):
    entry(supervisor)
    client.force_login(reader)
    response = client.get(f"{PATH}?{query}")
    assert response.status_code == 200
    assert response.context["filter_form"].errors
    assert not response.context["page_obj"]
    assert WorkspaceVisit.objects.get().scope == {"invalid": True}


def test_no_token_or_credential_is_ever_shown(client, reader, supervisor, connection):
    entry(supervisor, connection=connection, operation="whoami", client_name="Example reader")
    client.force_login(reader)
    body = get(client).content.decode()
    digest = hashlib.sha256(SECRET.encode()).hexdigest()
    for private in (SECRET, digest, "access_token", "refresh_token", "Bearer "):
        assert private not in body
    assert not {"digest", "token", "challenge"} & {
        field.name for field in Activity._meta.get_fields()
    }


def test_each_page_is_recorded_as_a_workspace_visit(client, reader, supervisor):
    for _ in range(3):
        entry(supervisor)
    client.force_login(reader)
    response = get(client, person=supervisor.pk, outcome="allowed", per_page=25)
    assert response.status_code == 200
    visit = WorkspaceVisit.objects.get()
    assert visit.account_id == reader.pk and visit.page == "assistants"
    assert visit.rows == 3 and visit.request_ref == response["X-Request-ID"]
    assert visit.scope["person"] == supervisor.pk
    assert visit.scope["outcome"] == "allowed"
    assert visit.scope["report"] == "assistants"
    assert visit.scope["page"] == 1 and visit.scope["sort"] == "-time"
    assert supervisor.username not in str(visit.scope)
    get(client)
    assert WorkspaceVisit.objects.count() == 2


def test_the_tab_is_part_of_the_workspace_navigation(client, reader):
    client.force_login(reader)
    page = client.get(reverse("access_review:workspace"))
    assert page.status_code == 200
    assert reverse("access_review:assistants") in page.content.decode()
    assert "Assistants" in page.content.decode()
