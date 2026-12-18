"""The laboratory set-up look-ups: declared fields only, pages in a stated order, the rule of the
page that shows the same records, and a content-free record of each call. Synthetic records only."""

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants import base, registry, setup_lookups
from assistants.models import Activity, Client, Connection, Disclosure, Policy
from assistants.schema import PAGE_SIZE, Field, Result, Tool
from catalog.models import CaseType, Fixative, Priority, Procedure, Stain
from catalog.services import create_stain
from clients.models import Client as Organization

from .helpers import account
from .test_transport import ISSUER, _modern, bearer

MARKER = "private-staff-text-77"
SETUP = tuple(tool.name for tool in setup_lookups.TOOLS)


@pytest.fixture
def records(db):
    """One active and one retired record of every set-up kind, each with every optional field
    filled, so that a field a look-up should not send would show."""
    CaseType.objects.create(code="SURG", name="Surgical pathology", kind="surgical", prefix="S")
    CaseType.objects.create(
        code="OLD", name="Retired cytology", kind="nongyn_cytology", prefix="X", is_active=False
    )
    Procedure.objects.create(code="PUNCH", name="Punch biopsy")
    Procedure.objects.create(code="SHAVE", name="Shave biopsy", is_active=False)
    Fixative.objects.create(code="NBF", name="10% neutral buffered formalin")
    Fixative.objects.create(code="FRESH", name="Fresh", is_active=False)
    Priority.objects.create(code="STAT", name="STAT", position=1)
    Priority.objects.create(code="ROUTINE", name="Routine", position=2, is_default=True)
    Priority.objects.create(code="OLD", name="Old rush", position=3, is_active=False)
    keeper = account("keeper", "supervisor")
    create_stain(actor=keeper, code="HE", name="Hematoxylin and eosin", kind="routine")
    Stain.objects.filter(code="HE").update(is_default=True)
    create_stain(
        actor=keeper,
        code="KI67",
        name="Ki-67",
        kind="ihc",
        needs_control=True,
        note=MARKER,
        clone=MARKER,
        supplier=MARKER,
        protocol_note=MARKER,
    )
    create_stain(actor=keeper, code="OLDPAS", name="Old PAS", kind="special")
    Stain.objects.filter(code="OLDPAS").update(is_active=False)
    Organization.objects.create(
        name="Example Dermatology",
        account_number="DERM1",
        email="front@derm.example",
        phone=MARKER,
        address_line1=MARKER,
        notes=MARKER,
    )
    Organization.objects.create(name="Closed Clinic", is_active=False)


def approved(tools):
    """A connection of a client services account, approved for these tools, and its token."""
    owner = User.objects.filter(username="owner").first() or account("owner", "client_services")
    registration = Client.objects.first() or Client.objects.create(
        client_id="reader",
        name="Example reader",
        redirect_uris=["https://reader.example/approve"],
        changed_by=owner,
    )
    return bearer(
        Connection.objects.create(
            user=owner,
            client_id=registration.client_id,
            client_name=registration.name,
            registration=registration,
            redirect_uri=registration.redirect_uris[0],
            resource=ISSUER + "/mcp",
            tools=list(tools),
            expires_at=timezone.now() + timedelta(days=1),
            password_digest=base.password_digest(owner),
        )
    )


@pytest.fixture
def staff(db, settings):
    """A connection approved for whoami and every set-up look-up."""
    settings.PUBLIC_URL = ISSUER
    settings.SECURE_SSL_REDIRECT = False
    owner = account("owner", "client_services")
    Policy.objects.create(is_enabled=True, roles=["client_services"], changed_by=owner)
    return approved(registry.TOOLS)


def call(token, name, arguments=None):
    params = {"name": name} if arguments is None else {"name": name, "arguments": arguments}
    reply = _modern(token, "tools/call", params=params, headers={"Mcp-Name": name})
    assert reply.status_code == 200
    return reply.json()["result"]


def test_every_lookup_returns_only_its_declared_fields(records, staff):
    """The build fails here first if a look-up would return a field without a class."""
    for tool in setup_lookups.TOOLS:
        result = call(staff, tool.name, {"include_retired": True})
        assert result["isError"] is False
        data = result["structuredContent"]
        assert json.loads(result["content"][0]["text"]) == data
        assert data["items"] and data["next_offset"] is None
        for row in data["items"]:
            assert row.keys() == tool.fields.keys()
            assert row["url"].startswith(ISSUER + "/")
        assert MARKER not in result["content"][0]["text"]
    for tool in registry.TOOLS.values():
        assert all(field.disclosure in Disclosure.values for field in tool.fields.values())
        assert tool.describe()["outputSchema"]["additionalProperties"] is False


def test_a_field_without_a_class_or_an_undeclared_field_is_never_returned():
    with pytest.raises(ValueError):
        Field("Note for staff", "")
    tool = Tool(
        "example",
        "Example",
        "Example.",
        {},
        {"name": Field("Name", Disclosure.SETUP)},
        lambda context, arguments: None,
        many=True,
        order="name",
    )
    assert tool.project(Result([{"name": "Ki-67"}])) == (
        {"items": [{"name": "Ki-67"}], "next_offset": None},
        (Disclosure.SETUP,),
    )
    for row in ({"name": "Ki-67", "note": MARKER}, {}, {"name": 67}):
        with pytest.raises(ValueError) as refused:
            tool.project(Result([row]))
        assert MARKER not in str(refused.value)
    with pytest.raises(ValueError):
        tool.project(Result([{"name": "x"}] * (PAGE_SIZE + 1)))


def test_lists_come_in_the_pages_order_with_their_page_address(records, staff):
    stains = call(staff, "list_stains")["structuredContent"]["items"]
    assert [row["code"] for row in stains] == ["HE", "KI67"]
    ki67 = Stain.objects.get(code="KI67")
    assert stains[1] == {
        "code": "KI67",
        "name": "Ki-67",
        "kind": ki67.get_kind_display(),
        "needs_control": True,
        "default": False,
        "active": True,
        "url": ISSUER + reverse("catalog:stain-detail", args=[ki67.pk]),
    }
    priorities = call(staff, "list_priorities", {"include_retired": True})["structuredContent"]
    assert [(row["code"], row["default"]) for row in priorities["items"]] == [
        ("STAT", False),
        ("ROUTINE", True),
        ("OLD", False),
    ]
    (client,) = call(staff, "list_client_organizations")["structuredContent"]["items"]
    organization = Organization.objects.get(account_number="DERM1")
    assert client == {
        "name": "Example Dermatology",
        "code": "DERM1",
        "active": True,
        "url": ISSUER + reverse("clients:client-detail", args=[organization.pk]),
    }
    (case_type,) = call(staff, "list_case_types")["structuredContent"]["items"]
    assert (case_type["prefix"], case_type["kind"]) == ("S", "Surgical pathology")


def test_pages_of_at_most_fifty_rows(db, staff):
    Procedure.objects.bulk_create(
        Procedure(code=f"P{number:03}", name=f"Procedure {number:03}") for number in range(51)
    )
    first = call(staff, "list_procedures")["structuredContent"]
    assert len(first["items"]) == PAGE_SIZE and first["next_offset"] == PAGE_SIZE
    second = call(staff, "list_procedures", {"offset": first["next_offset"]})["structuredContent"]
    assert [row["code"] for row in second["items"]] == ["P050"] and second["next_offset"] is None
    small = call(staff, "list_procedures", {"offset": 2, "limit": 2})["structuredContent"]
    assert [row["code"] for row in small["items"]] == ["P002", "P003"]
    assert small["next_offset"] == 4
    events = Activity.objects.filter(operation="list_procedures").order_by("occurred_at", "id")
    assert [event.row_count for event in events] == [50, 1, 2]
    assert all(event.classes == [Disclosure.SETUP] for event in events)


def test_arguments_are_checked_and_never_repeated_or_kept(records, staff, caplog):
    for arguments in (
        {"limit": PAGE_SIZE + 1},
        {"limit": 0},
        {"offset": -1},
        {"offset": "1"},
        {"include_retired": "yes"},
        {"include_retired": 1},
        {"search": MARKER},
        [MARKER],
    ):
        result = call(staff, "list_fixatives", arguments)
        assert result["isError"] is True
        assert result["content"][0]["text"] == "Check the look-up arguments."
    assert call(staff, "list_fixatives", {"offset": 0.0})["isError"] is False
    events = Activity.objects.filter(operation="list_fixatives")
    assert {event.outcome for event in events[1:]} == {Activity.Outcome.INVALID}
    assert all(event.row_count is None and event.classes == [] for event in events[1:])
    assert MARKER not in caplog.text + str(list(Activity.objects.values()))


def test_a_connection_keeps_the_lookups_it_was_approved_for(records, staff):
    """Connections approved before the set-up look-ups existed never gain them."""
    reader = approved(["whoami"])
    tools = _modern(reader, "tools/list").json()["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["whoami"]
    reply = _modern(
        reader, "tools/call", params={"name": "list_stains"}, headers={"Mcp-Name": "list_stains"}
    )
    assert reply.json()["error"]["code"] == -32602
    assert call(reader, "whoami")["structuredContent"]["lookups"] == []


def test_the_catalog_and_whoami_name_the_approved_lookups(staff):
    tools = _modern(staff, "tools/list").json()["result"]["tools"]
    # Approved for every tool, but not for case work: the case-work look-ups stay out.
    assert [tool["name"] for tool in tools] == list(registry.BASE_TOOLS)
    stains = next(tool for tool in tools if tool["name"] == "list_stains")
    assert stains["annotations"]["readOnlyHint"] is True
    assert stains["inputSchema"]["additionalProperties"] is False
    assert set(stains["inputSchema"]["properties"]) == {"include_retired", "offset", "limit"}
    assert stains["inputSchema"]["properties"]["limit"]["maximum"] == PAGE_SIZE
    assert stains["outputSchema"]["properties"]["items"]["maxItems"] == PAGE_SIZE
    assert call(staff, "whoami")["structuredContent"]["lookups"] == list(SETUP)
    whoami = Activity.objects.get(operation="whoami")
    assert whoami.row_count is None and whoami.classes == [Disclosure.ACCOUNT]


def test_the_lookup_applies_the_rule_of_the_page(records, staff):
    """Every staff role reads Reference data and Clients. An account without one is refused, and
    the refusal sends nothing."""
    connection = Connection.objects.get()
    user = User.objects.get(pk=connection.user_id)
    user.groups.clear()
    user.groups.add(Group.objects.get_or_create(name="no_such_role")[0])
    connection.user = user
    answer = registry.invoke(connection, None, "list_client_organizations", {})
    assert answer.outcome == Activity.Outcome.DENIED
    assert answer.result["isError"] is True and "Example" not in json.dumps(answer.result)
    assert answer.row_count is None and answer.classes == ()


def test_an_answer_that_does_not_match_its_declaration_is_refused_and_recorded(
    records, staff, monkeypatch, caplog
):
    tool = registry.TOOLS["list_fixatives"]
    leaking = Tool(
        tool.name,
        tool.title,
        tool.description,
        tool.arguments,
        tool.fields,
        lambda context, arguments: Result([{"name": "Fresh", "note": MARKER}]),
        many=True,
        order=tool.order,
    )
    monkeypatch.setitem(registry.TOOLS, tool.name, leaking)
    result = call(staff, "list_fixatives")
    assert result["isError"] is True and MARKER not in json.dumps(result)
    event = Activity.objects.get(operation="list_fixatives")
    assert event.outcome == Activity.Outcome.DENIED and event.row_count is None
    assert MARKER not in caplog.text
