"""Signed text through an assistant (docs/assistant-access.md#signed-text): the diagnoses and text
of one signed report version to a call, only through a connection approved for case work, clinical
text and patient identity, by a person who may read a version's content, each read recorded as the
version's page records it, marked with the assistant. Synthetic records only."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from access_review import selectors as review
from accounts.roles import PATIENT_CAPABILITY, REVIEW_ACCESS_CAPABILITY
from assistants import authorization, base, clients, registry, report_lookups
from assistants.models import Activity, Connection, Disclosure
from assistants.models import Client as Registration
from assistants.schema import Context, Field, Tool
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures
from reports.tests.test_readers import tamper

from .helpers import CALLBACK, ID, register
from .test_case_work import ISSUER, answer_text, case_connection, decide, names, start
from .test_case_work import admin as admin
from .test_case_work import allowed as allowed
from .test_case_work import enabled as enabled
from .test_lookups import call
from .test_transport import _modern, bearer

pytestmark = pytest.mark.django_db
SIGNED_TOOLS = ("read_report_version",)
# The patient's names and identifier value (cases.tests.conftest): never in a signed-text answer.
NAMES = ("Zzcasefamily", "Qqcasegiven")


def capability():
    return Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")


@pytest.fixture
def signing(admin, allowed):
    """The registered assistant with case work, clinical text and patient identity on."""
    return register(admin, allowed, clinical_text=True, patient_identity=True)


def signed_connection(user, registration, **changes):
    terms = {"clinical_text": True, "patient_identity": True} | changes
    return case_connection(user, registration, **terms)


@pytest.fixture
def signed_case(renderer, slide_case, signer):  # noqa: F405
    """`slide_case` signed out by `signer`, who also holds Can view patient information.
    Returns (case, version)."""
    signer.user_permissions.add(capability())
    case, _slide = slide_case
    return case, sign(signer, case)  # noqa: F405


@pytest.fixture
def reader(signer, signing, signed_case):  # noqa: F405
    """A token for the signer's connection approved for all three."""
    return bearer(signed_connection(signer, signing))


def read(token, number):
    return call(token, "read_report_version", {"version_number": number})


def refused_by_protocol(token, number):
    reply = _modern(
        token,
        "tools/call",
        params={"name": "read_report_version", "arguments": {"version_number": number}},
        headers={"Mcp-Name": "read_report_version"},
    )
    return reply.json()["error"]["code"] == -32602


# --- The offer and the approval -----------------------------------------------------------------


def test_signed_text_is_offered_only_with_clinical_text_and_patient_identity(
    admin,
    allowed,
    signer,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    assert registry.SIGNED_TOOLS == SIGNED_TOOLS
    assert not set(SIGNED_TOOLS) & set(
        registry.BASE_TOOLS + registry.CASE_TOOLS + registry.TEXT_TOOLS + registry.PATIENT_TOOLS
    )
    resolved = clients.resolve(ID, base.current_policy())
    for changes in ({"clinical_text": True}, {"clinical_text": False, "patient_identity": True}):
        register(admin, Registration.objects.get(), **changes)
        offer = registry.offer(viewer_signer, base.current_policy(), resolved)
        assert offer.signed_tools == () and offer.signed_descriptions == ()
    register(admin, Registration.objects.get(), clinical_text=True, patient_identity=True)
    policy = base.current_policy()
    offer = registry.offer(viewer_signer, policy, resolved)
    assert offer.signed_tools == SIGNED_TOOLS
    assert offer.signed_descriptions == ("Read a signed report version",)
    assert offer.approved(True, True, False)[-1] == "read_case_text"
    assert offer.approved(True, False, True)[-1] == "read_container_label"
    assert offer.approved(True, True, True)[-2:] == ("read_container_label", *SIGNED_TOOLS)
    # A pathologist without the capability is offered clinical text, but no signed text.
    plain = registry.offer(signer, policy, resolved)
    assert plain.text_tools and plain.signed_tools == () and plain.patient_tools == ()


def test_the_person_gets_signed_text_by_approving_both(
    client,
    signing,
    viewer_signer,  # noqa: F405
):
    client.force_login(viewer_signer)
    page = start(client)
    assert (
        "If you allow both clinical text and patient identity, the assistant can also do these "
        "as you, one signed report version at a time:" in page.text
    )
    assert "<li>Read a signed report version</li>" in page.text
    assert "the diagnoses and text of one signed report version at a time" in page.text
    # Said only where approving both brings it.
    Registration.objects.filter(pk=signing.pk).update(clinical_text=False)
    only_identity = start(client)
    assert 'name="patient_identity"' in only_identity.text
    assert "the diagnoses and text of one signed report version" not in only_identity.text
    assert "one signed report version at a time:" not in only_identity.text
    Registration.objects.filter(pk=signing.pk).update(clinical_text=True)
    page = start(client)

    returned = decide(client, page, case_work="on", patient_identity="on")
    assert returned.status_code == 302
    one = Connection.objects.get()
    assert "read_report_version" not in one.tools

    returned = decide(
        client, start(client), case_work="on", clinical_text="on", patient_identity="on"
    )
    assert returned.status_code == 302 and "code" in parse_qs(urlsplit(returned.url).query)
    both = Connection.objects.exclude(pk=one.pk).get()
    assert both.tools[-1] == "read_report_version"
    approval = Activity.objects.get(connection=both, action=Activity.Action.APPROVAL)
    assert approval.classes == [
        Disclosure.CASE_WORK,
        Disclosure.CLINICAL_TEXT,
        Disclosure.PATIENT_IDENTITY,
    ]


def test_approve_takes_signed_text_only_with_both(
    signing,
    viewer_signer,  # noqa: F405
):
    policy = base.current_policy()
    resolved = clients.resolve(ID, policy)
    offer = registry.offer(viewer_signer, policy, resolved)
    terms = {
        "user": viewer_signer,
        "client": resolved,
        "redirect_uri": CALLBACK,
        "challenge": "a" * 43,
        "expected_revision": policy.revision,
        "case_work": True,
    }
    refused = (None, None)
    for clinical_text, patient_identity in ((True, False), (False, True)):
        smuggled = offer.approved(True, clinical_text, patient_identity) + SIGNED_TOOLS
        assert (
            authorization.approve(
                **terms,
                tools=smuggled,
                clinical_text=clinical_text,
                patient_identity=patient_identity,
            )
            == refused
        )
    # Leaving it out when both are approved is refused too: the tools are exactly the offer's.
    short = offer.approved(True, True, True)[:-1]
    assert (
        authorization.approve(**terms, tools=short, clinical_text=True, patient_identity=True)
        == refused
    )
    assert not Connection.objects.exists()
    connection, code = authorization.approve(
        **terms, tools=offer.approved(True, True, True), clinical_text=True, patient_identity=True
    )
    assert code and connection.tools[-1] == "read_report_version"


# --- Reading a version --------------------------------------------------------------------------


def test_read_report_version_returns_the_signed_text_and_records_the_reveal(
    reader,
    signed_case,
    signer,  # noqa: F405
    make_user,  # noqa: F405
):
    case, version = signed_case
    result = read(reader, version.number.lower())
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "number": version.number,
        "case_number": case.number,
        "demonstration": False,
        "kind": "Original",
        "signed_by": data["signed_by"],
        "signed_at": data["signed_at"],
        "latest": True,
        "replaced_by": None,
        "findings_signature": [
            {
                "version": version.number,
                "signed_by": data["signed_by"],
                "signed_at": data["signed_at"],
            }
        ],
        "diagnoses": [
            {
                "parts": "A. Skin, back",
                "diagnosis": "Dermatofibroma.",
                "microscopic": "",
                "comment": "",
            }
        ],
        "clinical_history": case.clinical_history,
        "gross_descriptions": [
            {"part": "A. Skin, back", "description": "Received in formalin, an ellipse 12 mm."}
        ],
        "addendum": [],
        "amendment": [],
        "not_sent": [],
        "url": f"{ISSUER}/reports/{version.number}/",
    }
    assert data["signed_by"] and data["signed_at"].startswith(str(version.signed_at.year))
    assert json.loads(answer_text(result)) == data
    for name in NAMES:
        assert name not in answer_text(result)

    connection = Connection.objects.get()
    records = AccessRecord.objects.order_by("kind")
    assert [(r.kind, r.object_type, r.object_id) for r in records] == [
        (AccessKind.RECORD, "reports.reportversion", str(version.pk)),
        (AccessKind.REVEALED, "reports.reportversion", str(version.pk)),
    ]
    for record in records:
        assert (record.account_id, record.capacity) == (signer.pk, AccessCapacity.LABORATORY)
        assert record.assistant_connection_id == connection.pk
        assert record.patient_at_read_id == case.patient_id
        assert record.emergency_use_id is None
    # Access review lists both under the person, marked with the assistant.
    reviewer = make_user("signed-text-reviewer", "billing")  # noqa: F405
    reviewer.user_permissions.add(
        Permission.objects.get(
            codename=REVIEW_ACCESS_CAPABILITY, content_type__app_label="accounts"
        )
    )
    rows = review.selection(
        reviewer,
        {"page": 1, "per_page": 25, "sort": "-time", "report": "workspace", "source": "read"}
        | {"person": signer.pk},
    )["rows"]
    assert len(rows) == 2
    for row in rows:
        assert row["assistant"] == "Example reader" and row["case_number"] == case.number
        assert row["patient"]["pk"] == case.patient_id
    recorded = Activity.objects.get(operation="read_report_version")
    assert recorded.outcome == Activity.Outcome.ALLOWED
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.CLINICAL_TEXT]
    assert "Dermatofibroma" not in json.dumps(list(Activity.objects.values()), default=str)


def test_an_addendum_and_an_amendment_send_their_own_text(
    reader,
    signed_case,
    signer,  # noqa: F405
):
    case, original = signed_case
    added = addendum(signer, case, original, text="Deeper levels confirm the diagnosis.")
    data = read(reader, added.number)["structuredContent"]
    assert data["kind"] == "Addendum" and data["amendment"] == []
    assert data["addendum"] == [
        {
            "heading": f"Addendum to {original.number}",
            "text": "Deeper levels confirm the diagnosis.",
            "results": "",
            "signed_by": data["signed_by"],
            "signed_at": data["signed_at"],
        }
    ]
    assert data["diagnoses"][0]["diagnosis"] == "Dermatofibroma."
    # The findings are the original's, signed by its signer at its time, not the addendum's.
    first = read(reader, original.number)["structuredContent"]
    assert data["findings_signature"] == [
        {
            "version": original.number,
            "signed_by": first["signed_by"],
            "signed_at": first["signed_at"],
        }
    ]
    assert data["signed_at"] != first["signed_at"]

    amended = amendment(signer, case, added, reason="Correct the printed site.")
    data = read(reader, amended.number)["structuredContent"]
    assert data["kind"] == "Amended report"
    (corrected,) = data["amendment"]
    assert corrected["replaces"] == added.number
    assert corrected["reason"] == "Correct the printed site."
    assert corrected["category"] == "Example report detail (EXAMPLE)"
    assert "Site (A)" in corrected["changed_fields"]
    assert data["diagnoses"][0]["parts"] == "A. Updated site"
    # The addendum it replaced is kept with it, as the page shows it.
    assert data["addendum"][0]["text"] == "Deeper levels confirm the diagnosis."
    assert data["findings_signature"][0]["version"] == amended.number
    # The earlier version now names its replacement.
    earlier = read(reader, added.number)["structuredContent"]
    assert earlier["latest"] is False and earlier["replaced_by"] == amended.number

    # An addendum to the amended report carries the amended findings, signed by the amendment.
    later = addendum(signer, case, amended, text="Recut levels show no change.")
    data = read(reader, later.number)["structuredContent"]
    assert data["diagnoses"][0]["parts"] == "A. Updated site"
    assert data["findings_signature"][0]["version"] == amended.number
    assert data["addendum"][0]["heading"] == f"Addendum to {amended.number}"


def test_sections_it_does_not_send_are_named_by_the_page_headings():
    plain = {"addition": {}, "amendment": {}}
    assert report_lookups._not_sent(plain, {}) == []
    content = {
        "markers": [{"name": "Example marker"}],
        "cytology": {},
        "gynecology": {},
        "clinical": {},
        "amendment": {"preserved": {"referral": {}}},
    }
    shown = {
        "consultation": {"kind": "Example"},
        "intraoperative": [{}],
        "call_log": {"placement": "after_diagnoses"},
        "affected_parts": [{}],
    }
    assert report_lookups._not_sent(content, shown) == [
        "Consultation on outside material",
        "Send-out summary details",
        "Marker results",
        "Intraoperative consultations",
        "Cytology preparations",
        "Gynecologic screening",
        "Clinical results",
        "Call log",
        "Specimen condition and disposition",
    ]
    addendum_markers = {"addition": {"markers": [{}]}}
    assert report_lookups._not_sent(addendum_markers, {}) == ["Marker results"]


def test_an_unknown_version_answers_as_not_found_and_records_nothing(reader, signed_case):
    case, version = signed_case
    for number in (f"{case.number}-R2", "S99-999999-R1"):
        result = read(reader, number)
        assert result["isError"] is True
        assert answer_text(result) == report_lookups.NOT_FOUND
    for arguments in (
        {},
        {"version_number": case.number},
        {"version_number": f"{case.number}-R0"},
        {"version_number": version.number, "case_number": case.number},
    ):
        assert call(reader, "read_report_version", arguments)["isError"] is True
    assert not AccessRecord.objects.exists()


def test_a_version_too_large_to_answer_is_refused_and_records_nothing(
    reader, signed_case, monkeypatch
):
    _case, version = signed_case
    monkeypatch.setattr(report_lookups, "NESTED_LIMIT", 0)
    result = read(reader, version.number)
    assert result["isError"] is True
    assert answer_text(result) == report_lookups.TOO_LARGE
    assert not AccessRecord.objects.exists()


def test_a_damaged_version_is_refused_and_records_nothing(reader, signed_case, caplog):
    case, version = signed_case
    tamper("UPDATE reports_reportversion SET content_sha256 = %s", ["0" * 64])
    result = read(reader, version.number)
    assert result["isError"] is True
    assert answer_text(result) == report_lookups.DAMAGED
    assert not AccessRecord.objects.exists()
    assert Activity.objects.get(operation="read_report_version").outcome == (
        Activity.Outcome.INVALID
    )
    assert "Dermatofibroma" not in caplog.text and case.number not in caplog.text


# --- Who reaches it ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes", [{"clinical_text": False}, {"patient_identity": False}], ids=["identity", "text"]
)
def test_a_connection_approved_for_one_of_the_two_never_reaches_it(
    changes,
    signer,  # noqa: F405
    signing,
    signed_case,
):
    _case, version = signed_case
    token = bearer(signed_connection(signer, signing, **changes))
    assert "read_report_version" not in names(token)
    assert refused_by_protocol(token, version.number)
    assert not AccessRecord.objects.exists()


def test_a_connection_approved_before_signed_text_never_gains_it(
    signer,  # noqa: F405
    signing,
    signed_case,
):
    _case, version = signed_case
    earlier = [name for name in registry.TOOLS if name not in SIGNED_TOOLS]
    token = bearer(signed_connection(signer, signing, tools=earlier))
    assert "read_case_text" in names(token) and "read_report_version" not in names(token)
    assert refused_by_protocol(token, version.number)


@pytest.mark.parametrize("setting", ["clinical_text", "patient_identity"])
def test_it_stops_at_the_next_call_once_the_assistant_no_longer_allows_either(
    setting,
    reader,
    signing,
    signed_case,
):
    _case, version = signed_case
    assert names(reader)[-1] == "read_report_version"
    Registration.objects.filter(pk=signing.pk).update(**{setting: False})
    assert "read_report_version" not in names(reader)
    assert refused_by_protocol(reader, version.number)
    assert not AccessRecord.objects.exists()


def test_it_stops_once_the_person_no_longer_holds_the_capability(
    reader,
    signer,  # noqa: F405
    signed_case,
):
    _case, version = signed_case
    signer.user_permissions.remove(capability())
    assert "read_report_version" not in names(reader)
    assert refused_by_protocol(reader, version.number)
    assert not AccessRecord.objects.exists()
    # The handler checks again, whatever lists it.
    tool = registry.TOOLS["read_report_version"]
    with pytest.raises(PermissionDenied):
        tool.handler(Context(signer, (), 1), {"version_number": version.number})


# --- Declarations and the settings page ---------------------------------------------------------


def test_only_a_one_version_look_up_for_viewers_returns_signed_text():
    text = {"t": Field("T", Disclosure.CLINICAL_TEXT)}
    both = {"case_work": True, "clinical_text": True, "patient_identity": True}
    viewer = {"allowed": lambda user: True}
    for fields, flags in (
        (text, both),  # nobody checks who may use it
        (text, {**both, "many": True, "order": "x", **viewer}),
        (text, {**both, "case_work": False, **viewer}),
        ({**text, "n": Field("N", Disclosure.PATIENT_IDENTITY)}, {**both, **viewer}),
        ({"n": Field("N", Disclosure.CASE_WORK)}, {**both, **viewer}),
    ):
        with pytest.raises(ValueError):
            Tool("t", "T", "T.", {}, fields, None, **flags)
    Tool("t", "T", "T.", {}, text, None, **both, **viewer)
    tool = registry.TOOLS["read_report_version"]
    assert tool.case_work and tool.clinical_text and tool.patient_identity and not tool.many
    assert tool.describe()["inputSchema"]["required"] == ["version_number"]


def test_the_settings_page_shows_signed_text(client, admin, allowed):
    client.force_login(admin)
    page = client.get(reverse("assistants:settings"))
    assert (
        "Signed text: off. No assistant has both clinical text and patient identity switched on."
        in page.text
    )
    assert "<code>read_report_version</code>" in page.text
    register(admin, allowed, clinical_text=True, patient_identity=True)
    page = client.get(reverse("assistants:settings"))
    assert (
        "Signed text: only connections a person who holds Can view patient information approved "
        "for clinical text and patient identity with case work, through Example reader."
        in page.text
    )
