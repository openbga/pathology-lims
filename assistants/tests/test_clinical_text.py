"""Clinical text through an assistant (docs/assistant-access.md#clinical-text): a further setting on
top of case work for one registered assistant, approved separately by the person, one case at a
time, declared fields only, and each case read an access record marked with the assistant.
Synthetic records only."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse

from assistants import authorization, base, case_lookups, clients, registry
from assistants.models import Activity, Connection, Disclosure
from assistants.models import Client as Registration
from assistants.schema import Field, Tool
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures

from .helpers import CALLBACK, ID, REASON, connect, register
from .test_case_work import (
    STATEMENT,
    answer_text,
    case_connection,
    decide,
    names,
    start,
)
from .test_case_work import admin as admin
from .test_case_work import allowed as allowed
from .test_case_work import enabled as enabled
from .test_lookups import call
from .test_transport import _modern, bearer

pytestmark = pytest.mark.django_db
TEXT_TOOLS = ("read_case_text",)
# The patient's invented names (cases.tests.conftest): never part of clinical text.
IDENTITY = ("Zzcasefamily", "Qqcasegiven")


@pytest.fixture
def texting(admin, allowed):
    """The registered assistant with case work and clinical text on."""
    return register(admin, allowed, clinical_text=True)


def text_connection(user, registration, **changes):
    return case_connection(user, registration, **({"clinical_text": True} | changes))


@pytest.fixture
def reader(signer, texting):  # noqa: F405
    """A token for a pathologist's connection approved for case work and clinical text."""
    return bearer(text_connection(signer, texting))


# --- The setting --------------------------------------------------------------------------------


def test_clinical_text_needs_case_work_and_goes_with_it(admin, enabled):
    # Without case work it stays off, as case work does without Active.
    client = register(admin, agreement=STATEMENT, clinical_text=True)
    assert client.clinical_text is False and not client.allows_clinical_text
    client = register(admin, client, case_work=True, clinical_text=True)
    assert client.allows_clinical_text
    assert client.allows_case_work
    for cleared in ({"case_work": False}, {"is_active": False}):
        off = register(admin, client, **cleared)
        assert off.clinical_text is False
        client = register(admin, off, is_active=True, case_work=True, clinical_text=True)
    # The database keeps the rule too.
    with pytest.raises(IntegrityError), transaction.atomic():
        Registration.objects.filter(pk=client.pk).update(case_work=False)
    with pytest.raises(ValidationError):
        register(admin, client, clinical_text="yes")


def test_switching_clinical_text_off_ends_only_connections_approved_for_it(
    admin,
    texting,
    signer,  # noqa: F405
):
    plain = case_connection(signer, texting)
    reading = text_connection(signer, texting)
    texting = register(admin, texting, name="Example reader")  # no change
    reading.refresh_from_db()
    assert reading.ended_at is None
    register(admin, texting, clinical_text=False)
    reading.refresh_from_db()
    plain.refresh_from_db()
    assert reading.ended_at is not None and reading.end_reason == REASON
    assert plain.ended_at is None


def test_only_an_assistant_with_clinical_text_on_offers_it(admin, allowed, signer):  # noqa: F405
    assert registry.TEXT_TOOLS == TEXT_TOOLS
    assert not set(TEXT_TOOLS) & set(registry.CASE_TOOLS + registry.BASE_TOOLS)
    resolved = clients.resolve(ID, base.current_policy())
    assert registry.offer(signer, base.current_policy(), resolved).text_tools == ()
    register(admin, allowed, clinical_text=True)
    offer = registry.offer(signer, base.current_policy(), resolved)
    assert offer.case_tools == registry.CASE_TOOLS
    assert offer.text_tools == TEXT_TOOLS
    assert offer.text_descriptions == ("Read a case's clinical text",)
    by_document = clients.Resolved(
        client_id=ID, name="Example reader", redirect_uris=(CALLBACK,), registration_id=None
    )
    assert registry.offer(signer, base.current_policy(), by_document).text_tools == ()


# --- Approval -----------------------------------------------------------------------------------


def test_the_person_approves_clinical_text_with_case_work(client, texting, signer):  # noqa: F405
    client.force_login(signer)
    page = start(client)
    assert 'name="clinical_text"' in page.text and "It also allows clinical text." in page.text
    # Typed text is not promised to be free of names (unlike case work's fields).
    assert "The text is as staff typed it and can contain a name." in page.text

    returned = decide(client, page, case_work="on")
    assert returned.status_code == 302
    case_only = Connection.objects.get()
    assert case_only.case_work is True and case_only.clinical_text is False
    assert case_only.tools == [*registry.BASE_TOOLS, *registry.CASE_TOOLS]

    # Clinical text alone is refused on the page, which keeps the choice.
    page = start(client)
    alone = decide(client, page, clinical_text="on")
    assert alone.status_code == 200
    assert "Also allow case work to allow clinical text." in alone.text
    assert Connection.objects.count() == 1

    returned = decide(client, start(client), case_work="on", clinical_text="on")
    assert returned.status_code == 302 and "code" in parse_qs(urlsplit(returned.url).query)
    both = Connection.objects.exclude(pk=case_only.pk).get()
    assert both.case_work is True and both.clinical_text is True
    assert both.tools == [*registry.BASE_TOOLS, *registry.CASE_TOOLS, *TEXT_TOOLS]
    approval = Activity.objects.get(connection=both, action=Activity.Action.APPROVAL)
    assert approval.classes == [Disclosure.CASE_WORK, Disclosure.CLINICAL_TEXT]


def test_clinical_text_is_neither_shown_nor_accepted_where_the_assistant_does_not_allow_it(
    client,
    allowed,
    signer,  # noqa: F405
):
    client.force_login(signer)
    page = start(client)
    assert 'name="case_work"' in page.text and 'name="clinical_text"' not in page.text
    refused = decide(client, page, case_work="on", clinical_text="on")
    assert "error" in parse_qs(urlsplit(refused.url).query)
    assert not Connection.objects.exists()


def test_a_page_drawn_before_clinical_text_was_switched_off_is_refused(
    client,
    admin,
    texting,
    signer,  # noqa: F405
):
    client.force_login(signer)
    page = start(client)
    register(admin, texting, clinical_text=False)
    refused = decide(client, page, case_work="on", clinical_text="on")
    assert parse_qs(urlsplit(refused.url).query)["error"] == ["access_denied"]
    assert not Connection.objects.exists()


def test_approve_refuses_clinical_text_without_case_work_or_an_offer(admin, allowed, signer):  # noqa: F405
    policy = base.current_policy()
    terms = {
        "user": signer,
        "client": clients.resolve(ID, policy),
        "redirect_uri": CALLBACK,
        "challenge": "a" * 43,
        "expected_revision": policy.revision,
    }
    every = (*registry.BASE_TOOLS, *registry.CASE_TOOLS, *TEXT_TOOLS)
    refused = (None, None)
    # Not offered: the assistant allows case work only.
    assert (
        authorization.approve(**terms, tools=every, case_work=True, clinical_text=True) == refused
    )
    texting = register(admin, allowed, clinical_text=True)
    policy = base.current_policy()
    terms |= {"client": clients.resolve(ID, policy), "expected_revision": policy.revision}
    alone = {"tools": (*registry.BASE_TOOLS, *TEXT_TOOLS), "case_work": False}
    assert authorization.approve(**terms, **alone, clinical_text=True) == refused
    assert (
        authorization.approve(**terms, tools=every, case_work=True, clinical_text="yes") == refused
    )
    assert not Connection.objects.exists()
    connection, code = authorization.approve(
        **terms, tools=every, case_work=True, clinical_text=True
    )
    assert code and connection.clinical_text and connection.registration_id == texting.pk


# --- Reading a case's clinical text -------------------------------------------------------------


def test_read_case_text_returns_one_case_and_records_the_read(
    reader,
    case,
    grossed,  # noqa: F405
    signer,  # noqa: F405
):
    result = call(reader, "read_case_text", {"case_number": case.number.lower()})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "number": case.number,
        "clinical_history": "Lesion of the forearm, enlarging.",
        "clinical_diagnosis": case.clinical_diagnosis,
        "parts": [
            {
                "letter": "A",
                "site": "Skin, left forearm",
                "gross_description": "Received in formalin, a skin punch 4 mm.",
            },
            {"letter": "B", "site": "Skin, right shoulder", "gross_description": None},
        ],
        "url": f"https://lab.example/cases/{case.pk}/",
    }
    assert json.loads(answer_text(result)) == data
    assert all(value not in answer_text(result) for value in IDENTITY)

    (read,) = AccessRecord.objects.all()
    assert (read.account_id, read.kind, read.capacity) == (
        signer.pk,
        AccessKind.RECORD,
        AccessCapacity.LABORATORY,
    )
    assert (read.object_type, read.object_id) == ("cases.case", str(case.pk))
    assert read.assistant_connection_id == Connection.objects.get().pk
    assert read.patient_at_read_id == case.patient_id
    recorded = Activity.objects.get(operation="read_case_text")
    assert recorded.row_count is None
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.CLINICAL_TEXT]
    assert read.request_ref == recorded.request_ref


def test_a_cancelled_case_comes_without_gross_descriptions(
    reader,
    slide_case,
    accessioner,  # noqa: F405
):
    from cases.tests.issued import cancel_case

    case, _slide = slide_case
    before = call(reader, "read_case_text", {"case_number": case.number})["structuredContent"]
    assert before["parts"][0]["gross_description"] == "Received in formalin, an ellipse 12 mm."
    cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
    data = call(reader, "read_case_text", {"case_number": case.number})["structuredContent"]
    assert data["parts"] == [{"letter": "A", "site": "Skin, back", "gross_description": None}]
    assert "A cancelled case comes without gross descriptions" in (
        registry.TOOLS["read_case_text"].description
    )


def test_an_unknown_or_too_large_case_answers_without_a_read(reader, case, monkeypatch):  # noqa: F405
    missing = case.number[:-1] + ("1" if case.number[-1] != "1" else "2")
    result = call(reader, "read_case_text", {"case_number": missing})
    assert result["isError"] is True and answer_text(result) == case_lookups.NOT_FOUND
    monkeypatch.setattr(case_lookups, "NESTED_LIMIT", 1)
    result = call(reader, "read_case_text", {"case_number": case.number})
    assert result["isError"] is True and answer_text(result) == case_lookups.TOO_MANY_PARTS
    assert not AccessRecord.objects.exists()
    assert call(reader, "read_case_text", {"case_number": "Zzcasefamily"})["isError"] is True


# --- Who reaches it ------------------------------------------------------------------------------


def test_a_connection_approved_for_case_work_alone_never_reaches_clinical_text(
    texting,
    signer,
    case,  # noqa: F405
):
    token = bearer(case_connection(signer, texting))
    assert names(token) == [*registry.BASE_TOOLS, *registry.CASE_TOOLS]
    reply = _modern(
        token,
        "tools/call",
        params={"name": "read_case_text", "arguments": {"case_number": case.number}},
        headers={"Mcp-Name": "read_case_text"},
    )
    assert reply.json()["error"]["code"] == -32602
    assert not AccessRecord.objects.exists()
    # The approval is fixed in the database, and clinical text never comes without case work.
    connection = Connection.objects.get()
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        Connection.objects.filter(pk=connection.pk).update(clinical_text=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        connect(signer, texting, case_work=False, clinical_text=True)


def test_clinical_text_stops_at_the_next_call_once_the_assistant_no_longer_allows_it(
    reader,
    texting,
    case,  # noqa: F405
):
    assert names(reader)[-1] == "read_case_text"
    assert call(reader, "whoami")["structuredContent"]["lookups"][-1] == "read_case_text"
    # Changed outside the service (which would end the connection): each call checks again.
    Registration.objects.filter(pk=texting.pk).update(clinical_text=False)
    assert names(reader) == [*registry.BASE_TOOLS, *registry.CASE_TOOLS]
    reply = _modern(
        reader,
        "tools/call",
        params={"name": "read_case_text", "arguments": {"case_number": case.number}},
        headers={"Mcp-Name": "read_case_text"},
    )
    assert reply.json()["error"]["code"] == -32602
    # Case work, which the assistant still allows, goes on.
    assert call(reader, "open_case", {"case_number": case.number})["isError"] is False


# --- Declarations and the settings page ---------------------------------------------------------


def test_only_a_one_case_clinical_text_look_up_returns_clinical_text():
    text = {"a": Field("A", Disclosure.CLINICAL_TEXT)}
    mixed = {"n": Field("N", Disclosure.CASE_WORK), **text}
    for fields, flags in (
        (text, {"case_work": True}),  # clinical text from a case-work look-up
        (text, {}),
        (mixed, {"clinical_text": True}),  # without case work
        (mixed, {"case_work": True, "clinical_text": True, "many": True, "order": "x"}),
        ({"n": Field("N", Disclosure.CASE_WORK)}, {"case_work": True, "clinical_text": True}),
        (
            {"s": Field("S", Disclosure.SETUP), **text},
            {"case_work": True, "clinical_text": True},
        ),
        # A list of values from one answer, such as many cases' histories.
        (
            {**mixed, "l": Field("L", Disclosure.CLINICAL_TEXT, many=True)},
            {"case_work": True, "clinical_text": True},
        ),
    ):
        with pytest.raises(ValueError):
            Tool("t", "T", "T.", {}, fields, None, **flags)
    tool = registry.TOOLS["read_case_text"]
    assert tool.clinical_text and tool.case_work and not tool.many
    assert tool.describe()["inputSchema"]["required"] == ["case_number"]


def test_the_settings_page_shows_clinical_text(client, admin, allowed):
    client.force_login(admin)
    page = client.get(reverse("assistants:settings"))
    assert "Clinical text: off. No assistant has clinical text switched on." in page.text
    assert "Clinical text (patient information):" in page.text
    register(admin, allowed, clinical_text=True)
    page = client.get(reverse("assistants:settings"))
    assert "With clinical text" in page.text
    assert (
        "Clinical text: only connections a person approved for it with case work, through "
        "Example reader." in page.text
    )
    form = client.get(reverse("assistants:client-edit", args=[allowed.pk]))
    assert 'name="clinical_text"' in form.text
