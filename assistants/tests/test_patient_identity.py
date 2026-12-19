"""Patient identity through an assistant (docs/assistant-access.md#patient-identity): a further
setting on top of case work for one registered assistant, approved separately by a person who may
see patient information, one detail of one case's patient to a call, and each value sent recorded
as a reveal marked with the assistant. Synthetic records only."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY
from assistants import authorization, base, clients, patient_lookups, registry
from assistants.models import Activity, Connection, Disclosure
from assistants.models import Client as Registration
from assistants.schema import Context, Field, Tool
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures

from .helpers import CALLBACK, ID, REASON, connect, register
from .test_case_work import STATEMENT, answer_text, case_connection, decide, names, start
from .test_case_work import admin as admin
from .test_case_work import allowed as allowed
from .test_case_work import enabled as enabled
from .test_lookups import call
from .test_transport import _modern, bearer

pytestmark = pytest.mark.django_db
PATIENT_TOOLS = (
    "find_patient",
    "read_case_patient",
    "read_collection_age",
    "read_container_label",
)


@pytest.fixture
def naming(admin, allowed):
    """The registered assistant with case work and patient identity on."""
    return register(admin, allowed, patient_identity=True)


def identity_connection(user, registration, **changes):
    return case_connection(user, registration, **({"patient_identity": True} | changes))


@pytest.fixture
def revealer(viewer_signer, naming):  # noqa: F405
    """A token for a pathologist's connection approved for case work and patient identity, the
    pathologist holding Can view patient information."""
    return bearer(identity_connection(viewer_signer, naming))


def reveal(token, case, detail):
    return call(token, "read_case_patient", {"case_number": case.number, "detail": detail})


def refused_by_protocol(token, case):
    reply = _modern(
        token,
        "tools/call",
        params={
            "name": "read_case_patient",
            "arguments": {"case_number": case.number, "detail": "name"},
        },
        headers={"Mcp-Name": "read_case_patient"},
    )
    return reply.json()["error"]["code"] == -32602


# --- The setting --------------------------------------------------------------------------------


def test_patient_identity_needs_case_work_and_goes_with_it(admin, enabled):
    client = register(admin, agreement=STATEMENT, patient_identity=True)
    assert client.patient_identity is False and not client.allows_patient_identity
    client = register(admin, client, case_work=True, patient_identity=True)
    assert client.allows_patient_identity and not client.allows_clinical_text
    for cleared in ({"case_work": False}, {"is_active": False}):
        off = register(admin, client, **cleared)
        assert off.patient_identity is False
        client = register(admin, off, is_active=True, case_work=True, patient_identity=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        Registration.objects.filter(pk=client.pk).update(case_work=False)
    with pytest.raises(ValidationError):
        register(admin, client, patient_identity="yes")


def test_switching_patient_identity_off_ends_only_connections_approved_for_it(
    admin,
    naming,
    viewer_signer,  # noqa: F405
):
    plain = case_connection(viewer_signer, naming)
    revealing = identity_connection(viewer_signer, naming)
    register(admin, naming, patient_identity=False)
    revealing.refresh_from_db()
    plain.refresh_from_db()
    assert revealing.ended_at is not None and revealing.end_reason == REASON
    assert plain.ended_at is None


def test_only_a_person_who_may_see_patient_information_is_offered_it(
    admin,
    allowed,
    signer,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    assert registry.PATIENT_TOOLS == PATIENT_TOOLS
    assert not set(PATIENT_TOOLS) & set(
        registry.CASE_TOOLS + registry.BASE_TOOLS + registry.TEXT_TOOLS
    )
    policy = base.current_policy()
    resolved = clients.resolve(ID, policy)
    assert registry.offer(viewer_signer, policy, resolved).patient_tools == ()
    register(admin, allowed, patient_identity=True)
    policy = base.current_policy()
    offer = registry.offer(viewer_signer, policy, resolved)
    assert offer.patient_tools == PATIENT_TOOLS
    assert offer.patient_descriptions == (
        "Find a patient by number or identifier",
        "Reveal a detail of a case's patient",
        "Reveal a case's clinical age at collection",
        "Reveal a part's container label",
    )
    assert offer.text_tools == ()
    # The same assistant offers nothing of it to a pathologist without the capability.
    assert registry.offer(signer, policy, resolved).patient_tools == ()
    by_document = clients.Resolved(
        client_id=ID, name="Example reader", redirect_uris=(CALLBACK,), registration_id=None
    )
    assert registry.offer(viewer_signer, policy, by_document).patient_tools == ()


# --- Approval -----------------------------------------------------------------------------------


def test_the_person_approves_patient_identity_with_case_work(
    client,
    naming,
    viewer_signer,  # noqa: F405
):
    client.force_login(viewer_signer)
    page = start(client)
    assert 'name="patient_identity"' in page.text
    assert "It also allows patient identity, because you hold Can view patient information." in (
        page.text
    )
    assert "Approving confirms it is you for these reveals." in page.text

    alone = decide(client, page, patient_identity="on")
    assert alone.status_code == 200
    assert "Also allow case work to allow patient identity." in alone.text
    assert not Connection.objects.exists()

    returned = decide(client, start(client), case_work="on", patient_identity="on")
    assert returned.status_code == 302 and "code" in parse_qs(urlsplit(returned.url).query)
    row = Connection.objects.get()
    assert row.case_work is True and row.patient_identity is True and row.clinical_text is False
    usable = [n for n in registry.CASE_TOOLS if registry.TOOLS[n].usable_by(viewer_signer)]
    assert row.tools == [*registry.BASE_TOOLS, *usable, *PATIENT_TOOLS]
    approval = Activity.objects.get(connection=row, action=Activity.Action.APPROVAL)
    assert approval.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]


def test_patient_identity_is_neither_shown_nor_accepted_without_the_capability(
    client,
    naming,
    signer,  # noqa: F405
):
    client.force_login(signer)
    page = start(client)
    assert 'name="case_work"' in page.text and 'name="patient_identity"' not in page.text
    refused = decide(client, page, case_work="on", patient_identity="on")
    assert "error" in parse_qs(urlsplit(refused.url).query)
    assert not Connection.objects.exists()


def test_a_page_drawn_before_the_capability_was_removed_is_refused(
    client,
    naming,
    viewer_signer,  # noqa: F405
):
    client.force_login(viewer_signer)
    page = start(client)
    viewer_signer.user_permissions.remove(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    refused = decide(client, page, case_work="on", patient_identity="on")
    assert parse_qs(urlsplit(refused.url).query)["error"] == ["access_denied"]
    assert not Connection.objects.exists()


def test_approve_refuses_patient_identity_without_case_work_or_an_offer(
    admin,
    allowed,
    viewer_signer,  # noqa: F405
):
    policy = base.current_policy()
    terms = {
        "user": viewer_signer,
        "client": clients.resolve(ID, policy),
        "redirect_uri": CALLBACK,
        "challenge": "a" * 43,
        "expected_revision": policy.revision,
    }
    usable = tuple(n for n in registry.CASE_TOOLS if registry.TOOLS[n].usable_by(viewer_signer))
    every = (*registry.BASE_TOOLS, *usable, *PATIENT_TOOLS)
    refused = (None, None)
    assert (
        authorization.approve(**terms, tools=every, case_work=True, patient_identity=True)
        == refused
    )
    naming = register(admin, allowed, patient_identity=True)
    policy = base.current_policy()
    terms |= {"client": clients.resolve(ID, policy), "expected_revision": policy.revision}
    alone = {"tools": (*registry.BASE_TOOLS, *PATIENT_TOOLS), "case_work": False}
    assert authorization.approve(**terms, **alone, patient_identity=True) == refused
    assert (
        authorization.approve(**terms, tools=every, case_work=True, patient_identity=1) == refused
    )
    assert not Connection.objects.exists()
    connection, code = authorization.approve(
        **terms, tools=every, case_work=True, patient_identity=True
    )
    assert code and connection.patient_identity and connection.registration_id == naming.pk


# --- Revealing a detail -------------------------------------------------------------------------


def test_read_case_patient_reveals_one_detail_and_records_it(
    revealer,
    case,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    result = call(
        revealer, "read_case_patient", {"case_number": case.number.lower(), "detail": "name"}
    )
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "number": case.number,
        "demonstration": False,
        "patient_number": case.patient.number,
        "detail": "Name",
        "lines": ["Qqcasegiven Zzcasefamily"],
        "identifiers": [],
        "url": f"https://lab.example/patients/{case.patient_id}/",
    }
    assert json.loads(answer_text(result)) == data
    # Only the detail asked for: no date of birth.
    assert "1970" not in answer_text(result)

    connection = Connection.objects.get()
    records = AccessRecord.objects.order_by("kind")
    assert [(r.kind, r.object_type, r.object_id) for r in records] == [
        (AccessKind.RECORD, "cases.case", str(case.pk)),
        (AccessKind.REVEALED, "patients.patient", str(case.patient_id)),
    ]
    for record in records:
        assert (record.account_id, record.capacity) == (
            viewer_signer.pk,
            AccessCapacity.LABORATORY,
        )
        assert record.assistant_connection_id == connection.pk
        assert record.patient_at_read_id == case.patient_id
        assert record.emergency_use_id is None
    recorded = Activity.objects.get(operation="read_case_patient")
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]
    assert "Zzcasefamily" not in json.dumps(list(Activity.objects.values()), default=str)


def test_the_date_of_birth_comes_with_the_age_today(revealer, case):  # noqa: F405
    data = reveal(revealer, case, "birth_date")["structuredContent"]
    assert data["detail"] == "Date of birth"
    assert len(data["lines"]) == 2 and data["lines"][1].startswith("Age today: ")
    assert "1970" in data["lines"][0]
    assert data["identifiers"] == []


def test_a_detail_with_nothing_recorded_sends_and_records_no_value(revealer, case):  # noqa: F405
    data = reveal(revealer, case, "phone")["structuredContent"]
    assert data["detail"] == "Phone" and data["lines"] == [] and data["identifiers"] == []
    assert list(AccessRecord.objects.values_list("kind", flat=True)) == [AccessKind.RECORD]
    recorded = Activity.objects.get(operation="read_case_patient")
    assert recorded.classes == [Disclosure.CASE_WORK]


def test_each_identifier_revealed_is_recorded_against_it(
    revealer,
    case,  # noqa: F405
    identified,  # noqa: F405
):
    from patients.models import PatientIdentifier

    data = reveal(revealer, case, "identifiers")["structuredContent"]
    assert data["lines"] == []
    assert data["identifiers"] == [
        {
            "scheme": "Medical record number",
            "issuer": "Example General Hospital",
            "value": IDENTIFIER_VALUE,  # noqa: F405
        }
    ]
    identifier = PatientIdentifier.objects.get(patient=case.patient)
    revealed = AccessRecord.objects.get(kind=AccessKind.REVEALED)
    assert (revealed.object_type, revealed.object_id) == (
        "patients.patientidentifier",
        str(identifier.pk),
    )
    assert revealed.patient_at_read_id == case.patient_id
    assert revealed.assistant_connection_id == Connection.objects.get().pk


def test_an_unknown_case_or_detail_reveals_nothing(revealer, case):  # noqa: F405
    missing = case.number[:-1] + ("1" if case.number[-1] != "1" else "2")
    result = reveal(revealer, case.__class__(number=missing), "name")
    assert result["isError"] is True and answer_text(result) == patient_lookups.NOT_FOUND
    for arguments in (
        {"case_number": case.number, "detail": "family_name"},
        {"case_number": case.number},
        {"detail": "name"},
        {"case_number": case.number, "detail": "name", "patient_number": "PT-1"},
    ):
        assert call(revealer, "read_case_patient", arguments)["isError"] is True
    assert not AccessRecord.objects.exists()


# --- Who reaches it ------------------------------------------------------------------------------


def test_a_connection_approved_for_case_work_alone_never_reaches_patient_identity(
    naming,
    viewer_signer,  # noqa: F405
    case,  # noqa: F405
):
    token = bearer(case_connection(viewer_signer, naming))
    assert "read_case_patient" not in names(token)
    assert refused_by_protocol(token, case)
    assert not AccessRecord.objects.exists()
    connection = Connection.objects.get()
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        Connection.objects.filter(pk=connection.pk).update(patient_identity=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        connect(viewer_signer, naming, case_work=False, patient_identity=True)


def test_patient_identity_stops_at_the_next_call_once_the_assistant_no_longer_allows_it(
    revealer,
    naming,
    case,  # noqa: F405
):
    assert names(revealer)[-len(PATIENT_TOOLS) :] == list(PATIENT_TOOLS)
    Registration.objects.filter(pk=naming.pk).update(patient_identity=False)
    assert "read_case_patient" not in names(revealer)
    assert refused_by_protocol(revealer, case)
    assert call(revealer, "open_case", {"case_number": case.number})["isError"] is False


def test_patient_identity_stops_once_the_person_no_longer_holds_the_capability(
    revealer,
    viewer_signer,  # noqa: F405
    case,  # noqa: F405
):
    viewer_signer.user_permissions.remove(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    assert "read_case_patient" not in names(revealer)
    assert refused_by_protocol(revealer, case)
    assert not AccessRecord.objects.exists()
    # The handler checks again, whatever lists it.
    tool = registry.TOOLS["read_case_patient"]
    with pytest.raises(PermissionDenied):
        tool.handler(Context(viewer_signer, (), 1), {"case_number": case.number, "detail": "name"})


def test_patient_identity_stops_once_the_grant_has_ended(
    revealer,
    viewer_signer,  # noqa: F405
    case,  # noqa: F405
):
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import CapabilityEnd

    CapabilityEnd.objects.create(
        user=viewer_signer,
        permission=Permission.objects.get(
            codename=PATIENT_CAPABILITY, content_type__app_label="accounts"
        ),
        ends_at=timezone.now() - timedelta(days=1),
    )
    assert "read_case_patient" not in names(revealer)
    assert refused_by_protocol(revealer, case)
    assert not AccessRecord.objects.exists()


# --- Declarations and the settings page ---------------------------------------------------------


def test_only_a_one_patient_look_up_for_viewers_returns_patient_identity():
    named = {"a": Field("A", Disclosure.PATIENT_IDENTITY)}
    mixed = {"n": Field("N", Disclosure.CASE_WORK), **named}
    viewer = {"allowed": lambda user: True}
    for fields, flags in (
        (named, {"case_work": True}),  # patient identity from a case-work look-up
        (named, {}),
        (mixed, {"patient_identity": True, **viewer}),  # without case work
        (mixed, {"case_work": True, "patient_identity": True}),  # nobody checks who may use it
        (
            mixed,
            {"case_work": True, "patient_identity": True, "many": True, "order": "x", **viewer},
        ),
        (
            {**mixed, "t": Field("T", Disclosure.CLINICAL_TEXT)},
            {"case_work": True, "patient_identity": True, "clinical_text": True, **viewer},
        ),
        ({"n": Field("N", Disclosure.CASE_WORK)}, {"case_work": True, "patient_identity": True}),
    ):
        with pytest.raises(ValueError):
            Tool("t", "T", "T.", {}, fields, None, **flags)
    tool = registry.TOOLS["read_case_patient"]
    assert tool.patient_identity and tool.case_work and not tool.many
    assert tool.describe()["inputSchema"]["required"] == ["case_number", "detail"]


def test_the_settings_page_shows_patient_identity(client, admin, allowed):
    client.force_login(admin)
    page = client.get(reverse("assistants:settings"))
    assert "Patient identity: off. No assistant has patient identity switched on." in page.text
    assert "Patient identity (patient information):" in page.text
    register(admin, allowed, patient_identity=True)
    page = client.get(reverse("assistants:settings"))
    assert "With patient identity" in page.text
    assert (
        "Patient identity: only connections a person who holds Can view patient information "
        "approved for it with case work, through Example reader." in page.text
    )
    form = client.get(reverse("assistants:client-edit", args=[allowed.pk]))
    assert 'name="patient_identity"' in form.text
