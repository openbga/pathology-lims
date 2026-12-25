"""Only synthetic browser-to-application approvals. Never follow an assistant redirect."""

from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from accounts.models import SingleSignOnLink
from accounts.tests import conftest as sign_on
from accounts.tests.test_single_sign_on import sign_in
from assistants import registry
from assistants.models import Activity, Client, Connection, Policy
from clients.models import Client as Organization

from .helpers import PASSWORD, account

pytestmark = pytest.mark.django_db
# The local provider the account tests run, as a fixture here.
identity_provider = sign_on.provider
ISSUER = "https://lab.example"
DESTINATION = "https://reader.example/connect?theme=light"
LOCAL = "http://127.0.0.1:52801/connect"
REQUEST = {
    "client_id": "example-reader",
    "redirect_uri": DESTINATION,
    "state": "synthetic +/= decision",
    "resource": ISSUER + "/mcp",
    "response_type": "code",
    "scope": "mcp:read",
    "code_challenge": "a" * 43,
    "code_challenge_method": "S256",
}


@pytest.fixture
def person(client, settings):
    settings.PUBLIC_URL = ISSUER
    user = account("reviewer", "client_services")
    Policy.objects.create(is_enabled=True, roles=["client_services"], changed_by=user)
    Client.objects.create(
        client_id=REQUEST["client_id"],
        name="Example reader",
        changed_by=user,
        redirect_uris=[DESTINATION, LOCAL],
    )
    client.force_login(user)
    return user


def start(client, **changes):
    return client.get(reverse("assistants:authorize"), REQUEST | changes, secure=True)


def decide(client, page, **changes):
    choice = {"approval": page.context["form"]["approval"].value(), "decision": "approve"}
    return client.post(reverse("assistants:authorize"), choice | changes, secure=True)


def answer(response):
    assert response.status_code == 302
    assert "no-store" in response["Cache-Control"]
    assert response["Referrer-Policy"] == "no-referrer"
    url = urlsplit(response.url)
    assert url.netloc == "reader.example" and url.path == "/connect"
    result = parse_qs(url.query)
    assert result.pop("iss") == [ISSUER]
    assert result.pop("state") == [REQUEST["state"]]
    assert result.pop("theme") == ["light"]
    return result


SETUP = (
    "whoami",
    "list_case_types",
    "list_procedures",
    "list_fixatives",
    "list_priorities",
    "list_stains",
    "list_client_organizations",
)


def test_the_page_names_the_assistant_the_destination_and_only_setup(client, person):
    page = start(client)
    assert page.status_code == 200
    assert "Example reader" in page.text and "reader.example" in page.text
    assert "no-store" in page["Cache-Control"]
    assert page["Referrer-Policy"] == "same-origin"
    assert page.context["offer"].tools == SETUP
    for name in SETUP:
        assert registry.TOOLS[name].title in page.text
    assert "approval" in page.context["form"].fields
    for later in ("patient", "classes", "text", "contacts", "take_ticket"):
        assert f'name="{later}"' not in page.text
    assert "cannot read cases or patients" in page.text


@pytest.mark.confirmation
def test_approval_needs_confirmation_and_keeps_only_setup(client, person):
    page = start(client)
    assert page.status_code == 200
    missing = decide(client, page)
    assert "Enter your password" in missing.text
    assert not Connection.objects.exists()
    decision = decide(client, missing, confirm_password=PASSWORD)
    assert set(answer(decision)) == {"code"}
    row = Connection.objects.get()
    assert row.user == person and row.redirect_uri == DESTINATION
    assert row.tools == list(SETUP) and row.client_name == "Example reader"
    assert Activity.objects.get(connection=row).action == Activity.Action.APPROVAL
    assert decide(client, page).status_code == 400
    assert Connection.objects.count() == 1


def test_sign_in_and_off_switch(client, person):
    client.logout()
    response = start(client)
    assert urlsplit(response.url).path == reverse("account_login")
    Policy.objects.update(is_enabled=False)
    assert start(client).status_code == 404


def test_a_request_that_is_not_https_is_not_found(client, person, settings):
    settings.SECURE_SSL_REDIRECT = False
    response = client.get(reverse("assistants:authorize"), REQUEST)
    assert response.status_code == 404
    settings.PUBLIC_URL = "http://lab.example"
    assert start(client).status_code == 404


@pytest.mark.confirmation
def test_decline_needs_no_confirmation(client, person):
    local = start(client, redirect_uri=LOCAL)
    assert local.context["local"] and "Return to this computer" in local.text
    page = start(client)
    assert not page.context["local"]
    assert answer(decide(client, page, decision="deny")) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()
    event = Activity.objects.get()
    assert (event.action, event.account) == (Activity.Action.REFUSAL, person)
    assert event.outcome == Activity.Outcome.DENIED
    assert event.client_name == "Example reader"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"scope": "more"}, "invalid_scope"),
        ({"scope": "mcp:take_ticket"}, "invalid_scope"),
        ({"scope": "mcp:read mcp:unknown"}, "invalid_scope"),
        ({"scope": "mcp:read mcp:read"}, "invalid_scope"),
        ({"scope": "mcp:read\tmcp:cases"}, "invalid_scope"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": ""}, "invalid_request"),
        ({"resource": ISSUER + "/other"}, "invalid_target"),
        ({"resource": [ISSUER + "/mcp"] * 2}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
    ],
)
def test_protocol_error_only_goes_to_known_client(client, person, change, error):
    assert answer(start(client, **change)) == {"error": [error]}
    assert Activity.objects.get().outcome == Activity.Outcome.INVALID


def test_the_scope_may_be_left_out(client, person):
    request = {key: value for key, value in REQUEST.items() if key != "scope"}
    page = client.get(reverse("assistants:authorize"), request, secure=True)
    assert page.status_code == 200
    assert "code" in answer(decide(client, page))


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "unknown"},
        {"redirect_uri": DESTINATION + "&extra=value"},
        {"redirect_uri": [DESTINATION, LOCAL]},
        {"state": ["first", "second"]},
    ],
)
def test_no_redirect_on_unresolved_request(client, person, change):
    response = start(client, **change)
    assert response.status_code == 400 and "Location" not in response
    assert not Connection.objects.exists()
    assert "invalid or has expired" in response.content.decode()


def test_decision_bound_to_page_and_current_offer(client, person):
    page = start(client)
    assert answer(decide(client, page, patient="on")) == {"error": ["invalid_request"]}
    page = start(client)
    Policy.objects.update(revision=2)
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    page = start(client)
    Client.objects.update(name="Renamed reader")
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    page = start(client)
    person.groups.clear()
    assert answer(decide(client, page)) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()


def test_a_page_is_for_one_account_and_the_newest_page_only(client, person):
    first = start(client)
    second = start(client)
    assert decide(client, first).status_code == 400
    client.force_login(account("other", "client_services"))
    assert decide(client, second).status_code == 400
    assert not Connection.objects.exists()


def test_a_repeated_or_unknown_field_is_refused(client, person):
    page = start(client)
    posted = {"approval": page.context["form"]["approval"].value(), "decision": "approve"}
    repeated = client.post(
        reverse("assistants:authorize"),
        {**posted, "approval": [posted["approval"]] * 2},
        secure=True,
    )
    assert repeated.status_code == 400
    assert not Connection.objects.exists()


def test_browser_return_preserves_state_and_has_a_manual_link(client, person):
    page = start(client)
    result = client.post(
        reverse("assistants:authorize"),
        {"approval": page.context["form"]["approval"].value(), "decision": "deny"},
        secure=True,
        headers={"Accept": "text/html"},
    )
    assert result.status_code == 200
    assert result["Referrer-Policy"] == "no-referrer" and "no-store" in result["Cache-Control"]
    destination = result.context["destination"]
    assert result["Refresh"] == "0; url=" + destination
    url = urlsplit(destination)
    assert url.netloc == "reader.example"
    assert parse_qs(url.query) == {
        "theme": ["light"],
        "state": [REQUEST["state"]],
        "error": ["access_denied"],
        "iss": [ISSUER],
    }
    assert "Continue</a>" in result.text


def test_portal_account_is_refused_even_with_a_listed_role(client, person):
    organization = Organization.objects.create(name="Example clinic")
    portal = account("portal", "client_services", client=organization)
    client.force_login(portal)
    assert answer(start(client)) == {"error": ["access_denied"]}
    assert not Connection.objects.exists()


def test_an_account_without_a_listed_role_is_refused(client, person):
    client.force_login(account("biller", "billing"))
    assert answer(start(client)) == {"error": ["access_denied"]}
    Policy.objects.update(roles=["billing"])
    assert "code" in answer(decide(client, start(client)))
    assert Connection.objects.get().tools == list(SETUP)


def test_no_metadata_document_is_fetched_for_an_account_that_may_not_connect(
    client, person, monkeypatch
):
    from assistants import clients

    Policy.objects.update(metadata_hosts=["reader.example"])
    fetch = Mock(side_effect=AssertionError("fetched"))
    monkeypatch.setattr(clients, "_metadata", fetch)
    client.force_login(account("biller", "billing"))
    response = start(client, client_id="https://reader.example/client.json")
    assert response.status_code == 400 and "Location" not in response
    fetch.assert_not_called()
    # Starting again cannot help a person whose account may not connect, so the page says why.
    page = response.content.decode()
    assert "Your account may not connect an assistant" in page
    assert "invalid or has expired" not in page
    refusal = Activity.objects.get(action=Activity.Action.REFUSAL)
    assert refusal.outcome == Activity.Outcome.DENIED
    # A client registered by hand needs no fetch, so its return address still learns the refusal.
    assert answer(start(client)) == {"error": ["access_denied"]}


@pytest.mark.parametrize(
    "change", ["older tab", "tampered", "repeated field", "query string", "expired"]
)
def test_a_post_not_from_the_current_page_does_not_spend_it(client, person, change, monkeypatch):
    from assistants import consent

    older = start(client)
    newer = start(client)
    approval = older.context["form"]["approval"].value()
    current = {"approval": newer.context["form"]["approval"].value(), "decision": "approve"}
    url = reverse("assistants:authorize")
    if change == "older tab":
        stale = decide(client, older)
    elif change == "tampered":
        stale = decide(client, newer, approval=approval[:-2] + "xx")
    elif change == "repeated field":
        stale = client.post(url, current | {"decision": ["approve"] * 2}, secure=True)
    elif change == "query string":
        stale = client.post(url + "?state=other", current, secure=True)
    else:
        # The current page's own signature, read as older than the page's life.
        with monkeypatch.context() as patch:
            patch.setattr(consent, "REVIEW_SECONDS", -1)
            stale = decide(client, newer)
    assert stale.status_code == 400 and "Location" not in stale
    assert not Connection.objects.exists()
    # The person can still approve from the page they opened last.
    assert "code" in answer(decide(client, newer))


def test_a_role_removed_while_the_page_is_open_ends_that_page_without_a_fetch(
    client, person, monkeypatch
):
    from assistants import clients

    document = "https://reader.example/client.json"
    Policy.objects.update(metadata_hosts=["reader.example"])
    fetch = Mock(return_value=clients.Resolved(document, "Example document reader", (DESTINATION,)))
    monkeypatch.setattr(clients, "_metadata", fetch)
    page = start(client, client_id=document)
    assert page.status_code == 200 and fetch.call_count == 1
    Policy.objects.update(roles=["billing"])
    response = decide(client, page)
    # Nothing is fetched to check the return address, so nothing is sent back to it.
    assert response.status_code == 400 and "Location" not in response
    assert fetch.call_count == 1
    assert "Your account may not connect an assistant" in response.content.decode()
    assert not Connection.objects.exists()
    # The refused decision spent its page: approving it again after the role returns is refused.
    Policy.objects.update(roles=["client_services"])
    again = decide(client, page)
    assert again.status_code == 400 and "Location" not in again
    assert "invalid or has expired" in again.content.decode()
    assert not Connection.objects.exists()


@pytest.mark.confirmation
def test_approval_from_a_provider_session_needs_the_password(client, identity_provider, person):
    """A sign-in at the laboratory's provider (accounts.single_sign_on) is not the confirmation."""
    client.logout()
    SingleSignOnLink.objects.create(
        user=person, issuer=identity_provider.issuer, subject=sign_on.SSO_SUBJECT
    )
    sign_in(client)
    page = start(client)
    missing = decide(client, page)
    assert "Enter your password" in missing.text
    assert not Connection.objects.exists()
    decide(client, missing, confirm_password=PASSWORD)
    assert Connection.objects.get().user == person
