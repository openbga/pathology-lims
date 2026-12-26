"""Case work through an assistant (docs/assistant-access.md): only through a registered assistant
the laboratory switched case work on for, after recording its agreement; only for a connection the
person approved for it; declared fields only; and each case opened an access record marked with
the assistant. Synthetic records only."""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from assistants import base, case_lookups, clients, registry
from assistants.models import Activity, Connection, Disclosure, Policy
from assistants.models import Client as Registration
from assistants.schema import NESTED_LIMIT, Context, Field, Result, Tool
from cases.services import accession_case
from catalog.models import CaseType, SpecimenType
from consultations.tests import arrivals
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from patients.ages import age_range
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures
from reports.tests.conftest import sign

from .helpers import CALLBACK, ID, REASON, connect, register
from .test_lookups import call
from .test_transport import ISSUER, _modern, bearer

pytestmark = pytest.mark.django_db
STATEMENT = (
    "Data processing agreement DPA-EX-01 with Example Assistant Services, signed 2026-11-30."
)
# What a case-work answer must never carry: the patient's name, the clinical history and a part's
# site (cases.tests.conftest, histology.tests.conftest), all invented.
NEVER = ("Zzcasefamily", "Qqcasegiven", "Lesion of the forearm", "Skin, left forearm", "Skin, back")
CASE_FIELDS = set(case_lookups.TOOLS[0].fields)


@pytest.fixture
def admin(make_user):  # noqa: F405
    return make_user("assistant-admin", "admin")


@pytest.fixture
def enabled(settings, admin):
    settings.PUBLIC_URL = ISSUER
    settings.SECURE_SSL_REDIRECT = False
    settings.ASSISTANT_DEMO_CLIENTS = ()
    Policy.objects.create(
        is_enabled=True, roles=["pathologist", "client_services"], changed_by=admin
    )


@pytest.fixture
def allowed(admin, enabled):
    """The registered assistant, with the agreement recorded and case work on."""
    return register(admin, agreement=STATEMENT, case_work=True)


def case_connection(user, registration, **changes):
    terms = {"tools": list(registry.TOOLS), "case_work": True} | changes
    return connect(user, registration, **terms)


@pytest.fixture
def worker(signer, allowed):  # noqa: F405
    """A token for a pathologist's connection approved for case work."""
    return bearer(case_connection(signer, allowed))


def answer_text(result):
    return result["content"][0]["text"]


# --- The setting and its agreement --------------------------------------------------------------


def test_case_work_needs_an_active_assistant_and_a_recorded_agreement(admin, enabled):
    with pytest.raises(ValidationError) as missing:
        register(admin, case_work=True)
    assert "agreement" in missing.value.message_dict
    assert not Registration.objects.exists()
    # An inactive assistant never has case work: asking for both keeps it off.
    blocked = register(admin, is_active=False, agreement=STATEMENT, case_work=True)
    assert blocked.case_work is False and blocked.agreement == STATEMENT

    client = register(admin, blocked, is_active=True, agreement=f"  {STATEMENT}  ", case_work=True)
    assert client.agreement == STATEMENT
    assert client.agreed_by == admin and client.agreed_at is not None
    assert client.allows_case_work
    event = AuditEvent.objects.filter(action="assistants.client_changed").latest("occurred_at")
    assert event.after["agreement"] == STATEMENT and event.after["case_work"] is True
    assert event.after["agreed_by"] == admin.pk and event.reason == REASON

    # The database keeps the rule too.
    with pytest.raises(IntegrityError), transaction.atomic():
        Registration.objects.filter(pk=client.pk).update(
            agreement="", agreed_by=None, agreed_at=None
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Registration.objects.filter(pk=client.pk).update(is_active=False)


def test_withdrawing_case_work_or_changing_the_agreement_ends_only_case_work_connections(
    admin,
    allowed,
    signer,  # noqa: F405
):
    plain = connect(signer, allowed, tools=list(registry.BASE_TOOLS))
    first = case_connection(signer, allowed)
    allowed = register(admin, allowed, agreement=STATEMENT + " Renewed 2026-12-01.")
    first.refresh_from_db()
    assert first.ended_at is not None and first.end_reason == REASON
    assert allowed.agreed_at is not None

    second = case_connection(signer, allowed)
    allowed = register(admin, allowed, name="Example reader")  # no change to case work
    second.refresh_from_db()
    assert second.ended_at is None
    register(admin, allowed, case_work=False)
    second.refresh_from_db()
    plain.refresh_from_db()
    assert second.ended_at is not None
    assert plain.ended_at is None


def test_clearing_active_alone_blocks_the_assistant_and_its_case_work(admin, allowed, signer):  # noqa: F405
    first = case_connection(signer, allowed)
    blocked = register(admin, allowed, is_active=False)
    first.refresh_from_db()
    assert blocked.is_active is False and blocked.case_work is False
    assert first.ended_at is not None


def test_only_a_registered_assistant_with_case_work_on_offers_it(admin, enabled, signer):  # noqa: F405
    policy = base.current_policy()
    by_document = clients.Resolved(
        client_id=ID, name="Example reader", redirect_uris=(CALLBACK,), registration_id=None
    )
    assert registry.offer(signer, policy, by_document).case_tools == ()
    client = register(admin, agreement=STATEMENT)
    resolved = clients.resolve(ID, base.current_policy())
    assert registry.offer(signer, policy, resolved).case_tools == ()
    register(admin, client, case_work=True)
    offer = registry.offer(signer, base.current_policy(), resolved)
    assert offer.tools == registry.BASE_TOOLS
    assert (
        offer.case_tools
        == registry.CASE_TOOLS
        == (
            "find_cases",
            "open_case",
            "grossing_queue",
            "microtomy_queue",
            "read_worklist",
        )
    )


# --- Approval -----------------------------------------------------------------------------------

REQUEST = {
    "client_id": ID,
    "redirect_uri": CALLBACK,
    "state": "synthetic-state",
    "resource": ISSUER + "/mcp",
    "response_type": "code",
    "scope": "mcp:read",
    "code_challenge": "a" * 43,
    "code_challenge_method": "S256",
}


def start(browser):
    return browser.get(reverse("assistants:authorize"), REQUEST, secure=True)


def decide(browser, page, **choice):
    data = {"approval": page.context["form"]["approval"].value(), "decision": "approve"}
    return browser.post(reverse("assistants:authorize"), data | choice, secure=True)


def returned_code(response):
    assert response.status_code == 302
    return parse_qs(urlsplit(response.url).query)["code"]


def test_the_person_approves_case_work_separately(client, allowed, signer):  # noqa: F405
    client.force_login(signer)
    page = start(client)
    assert page.status_code == 200
    assert 'name="case_work"' in page.text and "Patient information" in page.text
    assert page.context["offer"].case_tools == registry.CASE_TOOLS

    returned_code(decide(client, page))
    without = Connection.objects.get()
    assert without.case_work is False and without.tools == list(registry.BASE_TOOLS)

    returned_code(decide(client, start(client), case_work="on"))
    with_case_work = Connection.objects.exclude(pk=without.pk).get()
    assert with_case_work.case_work is True
    assert with_case_work.tools == [*registry.BASE_TOOLS, *registry.CASE_TOOLS]
    approval = Activity.objects.get(connection=with_case_work, action=Activity.Action.APPROVAL)
    assert approval.classes == [Disclosure.CASE_WORK]


def test_case_work_is_neither_shown_nor_accepted_where_the_assistant_does_not_allow_it(
    client,
    admin,
    enabled,
    signer,  # noqa: F405
):
    register(admin, agreement=STATEMENT)
    client.force_login(signer)
    page = start(client)
    assert 'name="case_work"' not in page.text
    assert "It cannot read cases or patients." in page.text
    refused = decide(client, page, case_work="on")
    assert "error" in parse_qs(urlsplit(refused.url).query)
    assert not Connection.objects.exists()


def test_a_page_drawn_before_case_work_was_switched_off_is_refused(
    client,
    admin,
    allowed,
    signer,  # noqa: F405
):
    client.force_login(signer)
    page = start(client)
    register(admin, allowed, case_work=False)
    refused = decide(client, page, case_work="on")
    assert parse_qs(urlsplit(refused.url).query)["error"] == ["access_denied"]
    assert not Connection.objects.exists()


def test_approve_refuses_case_work_the_assistant_does_not_offer(admin, enabled, signer):  # noqa: F405
    from assistants import authorization

    register(admin, agreement=STATEMENT)
    policy = base.current_policy()
    resolved = clients.resolve(ID, policy)
    terms = {
        "user": signer,
        "client": resolved,
        "redirect_uri": CALLBACK,
        "challenge": "a" * 43,
        "expected_revision": policy.revision,
    }
    every = (*registry.BASE_TOOLS, *registry.CASE_TOOLS)
    assert authorization.approve(**terms, tools=every, case_work=True) == (None, None)
    assert authorization.approve(**terms, tools=every, case_work=False) == (None, None)
    assert not Connection.objects.exists()


# --- Finding cases ------------------------------------------------------------------------------


@pytest.fixture
def three_cases(case, slide_case, accessioner, accession_args, punch, formalin, received):  # noqa: F405
    """`case` (two parts, Accessioned, received an hour ago), the slide case (Ready for review,
    assigned to the signer) and an older one received three days ago."""
    from histology.tests.helpers import accession_case

    older = accession_case(
        actor=accessioner,
        **accession_args(
            received_at=received - timedelta(days=3),
            collected_on=timezone.localdate(received - timedelta(days=4)),
            submitter_reference="REF-EX-0042",
        ),
    )
    return case, slide_case[0], older


def test_find_cases_returns_declared_fields_newest_received_first(worker, three_cases, signer):  # noqa: F405
    first, ready, older = three_cases
    result = call(worker, "find_cases")
    assert result["isError"] is False
    rows = result["structuredContent"]["items"]
    assert [row["number"] for row in rows] == [ready.number, first.number, older.number]
    assert all(row.keys() == CASE_FIELDS for row in rows)
    assert rows[0]["stage"] == "Ready for review"
    assert rows[0]["assigned_pathologist"] == signer.username
    assert rows[1]["assigned_pathologist"] is None
    assert rows[1]["patient_number"] == first.patient.number
    first.refresh_from_db()
    assert first.age_range_upper_years is not None
    assert rows[1]["age_range"] == age_range(first.age_range_upper_years, first.age_estimated)
    assert rows[1]["url"] == f"{ISSUER}/cases/{first.pk}/"
    assert rows[1]["received_at"].startswith(
        timezone.localtime(first.received_at).date().isoformat()
    )
    text = answer_text(result)
    assert all(value not in text for value in NEVER)
    recorded = Activity.objects.get(operation="find_cases")
    assert recorded.row_count == 3 and recorded.classes == [Disclosure.CASE_WORK]
    # A list is recorded by its count with the call, never as a read of each case.
    assert not AccessRecord.objects.exists()


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"assigned": "to_me"}, ["ready"]),
        ({"assigned": "to_nobody"}, ["first", "older"]),
        ({"stage": "ready_for_review"}, ["ready"]),
        ({"stage": "open"}, ["ready", "first", "older"]),
        ({"reference": "ref-ex-0042"}, ["older"]),
        ({"case_type": "SURG", "priority": "ROUTINE"}, ["ready", "first", "older"]),
        ({"case_type": "NONGYN"}, []),
        ({"received_to": "older"}, ["older"]),
        ({"received_from": "first"}, ["ready", "first"]),
    ],
)
def test_find_cases_filters(worker, three_cases, arguments, expected):
    cases = dict(zip(("first", "ready", "older"), three_cases, strict=True))
    for key in ("received_from", "received_to"):
        if key in arguments:
            day = timezone.localtime(cases[arguments[key]].received_at).date()
            arguments = arguments | {key: day.isoformat()}
    rows = call(worker, "find_cases", arguments)["structuredContent"]["items"]
    assert [row["number"] for row in rows] == [cases[name].number for name in expected]


def test_find_cases_by_number_ignores_letter_case_and_pages(worker, three_cases):
    first, ready, older = three_cases
    rows = call(worker, "find_cases", {"case_number": first.number.lower()})
    assert [row["number"] for row in rows["structuredContent"]["items"]] == [first.number]
    page = call(worker, "find_cases", {"limit": 2})["structuredContent"]
    assert len(page["items"]) == 2 and page["next_offset"] == 2
    rest = call(worker, "find_cases", {"limit": 2, "offset": 2})["structuredContent"]
    assert [row["number"] for row in rest["items"]] == [older.number]
    assert rest["next_offset"] is None


@pytest.mark.parametrize(
    "arguments",
    [
        {"stage": "somewhere"},
        {"received_from": "2026-02-30"},
        {"received_to": "9999-12-31"},
        {"received_from": "20261201"},
        {"case_number": "S26-12"},
        {"assigned": "to_someone"},
        {"reference": "R" * 61},
        {"patient_name": "Zzcasefamily"},
    ],
)
def test_find_cases_refuses_other_arguments_without_repeating_them(worker, arguments):
    result = call(worker, "find_cases", arguments)
    assert result["isError"] is True
    assert answer_text(result) == "Check the look-up arguments."
    assert Activity.objects.get(operation="find_cases").outcome == Activity.Outcome.INVALID


# --- Opening a case -----------------------------------------------------------------------------


def test_open_case_returns_its_material_and_records_the_read_marked_with_the_assistant(
    worker,
    slide_case,
    signer,  # noqa: F405
):
    case, slide = slide_case
    result = call(worker, "open_case", {"case_number": case.number})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data.keys() == set(case_lookups.TOOLS[1].fields)
    assert data["number"] == case.number and data["stage"] == "Ready for review"
    assert data["assigned_pathologist"] == signer.username
    assert data["parts"] == [
        {
            "letter": "A",
            "specimen_type": "",
            "procedure": "Punch biopsy",
            "fixative": "10% neutral buffered formalin",
        }
    ]
    assert data["blocks"] == [{"label": f"{case.number}-A1", "part": "A", "withdrawn": False}]
    assert data["slides"] == [
        {
            "label": f"{case.number}-A1-1",
            "part": "A",
            "block": f"{case.number}-A1",
            "kind": "Initial",
            "stain": "Hematoxylin and eosin (HE)",
            "state": "Checked",
        }
    ]
    assert data["report_versions"] == []
    assert json.loads(answer_text(result)) == data
    assert all(value not in answer_text(result) for value in NEVER)

    (read,) = AccessRecord.objects.all()
    connection = Connection.objects.get()
    assert (read.account_id, read.kind, read.capacity) == (
        signer.pk,
        AccessKind.RECORD,
        AccessCapacity.LABORATORY,
    )
    assert (read.object_type, read.object_id) == ("cases.case", str(case.pk))
    assert read.assistant_connection_id == connection.pk
    assert read.patient_at_read_id == case.patient_id and read.emergency_use_id is None
    call_record = Activity.objects.get(operation="open_case")
    assert call_record.row_count is None and call_record.classes == [Disclosure.CASE_WORK]
    assert read.request_ref == call_record.request_ref


def test_open_case_shows_local_slide_details_without_outside_wording(
    worker,
    accessioner,
    consultation_args,
    signer,  # noqa: F405
):
    case = accession_case(actor=accessioner, **consultation_args())
    result = call(worker, "open_case", {"case_number": case.number})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data["parts"] == [{"letter": "A", "specimen_type": "", "procedure": "", "fixative": ""}]
    [slide] = data["slides"]
    assert slide["label"] == f"{case.number}-A-1" and slide["block"] is None
    assert slide["kind"] == "Received slide"
    for value in (arrivals.MARKING, arrivals.DIAGNOSIS.split(",")[0], arrivals.REFERENCE):
        assert value.strip() not in json.dumps(result, ensure_ascii=False)
    read = AccessRecord.objects.get(account=signer, object_type="cases.case")
    assert (
        read.object_id == str(case.pk)
        and read.assistant_connection_id == Connection.objects.get().pk
    )


def test_open_case_names_the_specimen_types_of_a_clinical_case(
    worker, accessioner, accession_args, db
):
    kind = CaseType.objects.create(code="CLIN", name="Clinical", kind="clinical", prefix="L")
    serum = SpecimenType.objects.create(code="SERUM", name="Serum")
    part = {"specimen_type": serum, "container_label": "Zzsealed", "site_text": "Zzleft arm"}
    case = accession_case(actor=accessioner, **accession_args(case_type=kind, parts=[part]))
    result = call(worker, "open_case", {"case_number": case.number})
    data = result["structuredContent"]
    assert data["parts"] == [
        {"letter": "A", "specimen_type": "Serum", "procedure": "", "fixative": ""}
    ]
    assert data["stage"] == "Accessioned" and data["blocks"] == data["slides"] == []
    assert "Zz" not in answer_text(result)
    [found] = call(worker, "find_cases", {"case_number": case.number})["structuredContent"]["items"]
    assert found["number"] == case.number
    # No pathologist takes a clinical case, so it is not one that waits for one.
    unassigned = call(worker, "find_cases", {"assigned": "to_nobody"})["structuredContent"]
    assert unassigned["items"] == []


def test_open_case_lists_report_versions_once_signed(renderer, worker, slide_case, signer):  # noqa: F405
    case, _slide = slide_case
    version = sign(signer, case)
    data = call(worker, "open_case", {"case_number": case.number})["structuredContent"]
    assert data["stage"] == "Signed out"
    (shown,) = data["report_versions"]
    assert shown["number"] == version.number == f"{case.number}-R1"
    assert shown["kind"] == "Original" and shown["latest"] is True
    assert shown["replaced_by"] is None
    assert shown["url"] == f"{ISSUER}/reports/{version.number}/"


def test_an_unknown_case_answers_as_not_found_and_records_no_read(worker, case):  # noqa: F405
    missing = case.number[:-1] + ("1" if case.number[-1] != "1" else "2")
    result = call(worker, "open_case", {"case_number": missing})
    assert result["isError"] is True
    assert answer_text(result) == case_lookups.NOT_FOUND
    assert missing not in answer_text(result)
    assert not AccessRecord.objects.exists()
    assert Activity.objects.get(operation="open_case").outcome == Activity.Outcome.INVALID
    assert call(worker, "open_case", {})["isError"] is True


def test_an_answer_that_fails_its_declaration_leaves_no_read(worker, case, monkeypatch):  # noqa: F405
    tool = registry.TOOLS["open_case"]

    def leaking(context, arguments):
        result = tool.handler(context, arguments)
        result.data["parts"][0]["site"] = "Skin, left forearm"
        return result

    monkeypatch.setitem(
        registry.TOOLS,
        tool.name,
        Tool(
            tool.name,
            tool.title,
            tool.description,
            tool.arguments,
            tool.fields,
            leaking,
            required=tool.required,
            case_work=True,
        ),
    )
    result = call(worker, "open_case", {"case_number": case.number})
    assert result["isError"] is True and "Skin" not in answer_text(result)
    assert not AccessRecord.objects.exists()
    assert Activity.objects.get(operation="open_case").outcome == Activity.Outcome.DENIED


def test_a_case_too_large_to_answer_is_refused_and_records_no_read(
    worker,
    slide_case,
    monkeypatch,  # noqa: F405
):
    case, _slide = slide_case
    monkeypatch.setattr(case_lookups, "NESTED_LIMIT", 0)
    result = call(worker, "open_case", {"case_number": case.number})
    assert result["isError"] is True
    assert answer_text(result) == case_lookups.TOO_LARGE
    assert not AccessRecord.objects.exists()
    assert Activity.objects.get(operation="open_case").outcome == Activity.Outcome.INVALID


def test_a_cancelled_case_opens_with_its_parts_only_as_in_the_application(
    worker,
    slide_case,
    accessioner,  # noqa: F405
):
    from cases.tests.issued import cancel_case

    case, _slide = slide_case
    cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
    result = call(worker, "open_case", {"case_number": case.number})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data["stage"] == "Cancelled"
    assert [part["letter"] for part in data["parts"]] == ["A"]
    # The block and slide pages no longer open a cancelled case; the description says so.
    assert data["blocks"] == data["slides"] == data["report_versions"] == []
    assert "A cancelled case comes with its details and parts only" in (
        registry.TOOLS["open_case"].description
    )
    (read,) = AccessRecord.objects.all()
    assert read.object_id == str(case.pk)


# --- The grossing and microtomy queues and the worklist ------------------------------------------


def _numbers(result):
    assert result["isError"] is False
    return [row["number"] for row in result["structuredContent"]["items"]]


def test_the_grossing_queue_lists_cases_to_gross_as_the_page_does(worker, three_cases):
    first, ready, older = three_cases
    result = call(worker, "grossing_queue")
    rows = result["structuredContent"]["items"]
    # Same priority, so oldest received first; the case ready for review has nothing to gross.
    assert [row["number"] for row in rows] == [older.number, first.number]
    assert all(row.keys() == set(registry.TOOLS["grossing_queue"].fields) for row in rows)
    assert rows[1]["parts_to_gross"] == 2 and rows[1]["on_hold"] is False
    assert rows[1]["case_type"] and rows[1]["priority"]
    assert rows[1]["url"] == f"{ISSUER}/histology/cases/{first.pk}/"
    assert rows[1]["received_at"] == timezone.localtime(first.received_at).isoformat()
    # The page shows no patient, and neither does the look-up.
    text = answer_text(result)
    assert first.patient.number not in text and all(value not in text for value in NEVER)
    recorded = Activity.objects.get(operation="grossing_queue")
    assert recorded.row_count == 2 and recorded.classes == [Disclosure.CASE_WORK]
    assert not AccessRecord.objects.exists()

    assert _numbers(call(worker, "grossing_queue", {"case_type": "SURG"})) == [
        older.number,
        first.number,
    ]
    assert _numbers(call(worker, "grossing_queue", {"case_type": "NONGYN"})) == []
    assert _numbers(call(worker, "grossing_queue", {"priority": "ROUTINE", "limit": 1})) == [
        older.number
    ]
    assert call(worker, "grossing_queue", {"stage": "open"})["isError"] is True


def test_the_microtomy_queue_lists_blocks_waiting_to_be_cut(
    worker,
    case,
    slide_case,
    assistant,  # noqa: F405
    histotechnologist,  # noqa: F405
):
    from histology.checking import reject_slide
    from histology.services import gross_part

    part = case.parts.order_by("sequence").first()
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin, a core 4 mm.",
        submission="entire",
        tissue_kept=False,
        blocks=["Core", "Core"],
    )
    ready, slide = slide_case
    reject_slide(
        actor=histotechnologist,
        case_id=ready.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=True,
    )
    result = call(worker, "microtomy_queue")
    rows = result["structuredContent"]["items"]
    # Received together, so by case (the page's order), then part and block.
    assert ready.received_at == case.received_at and case.pk < ready.pk
    assert [row["block"] for row in rows] == [
        f"{case.number}-A1",
        f"{case.number}-A2",
        f"{ready.number}-A1",
    ]
    assert all(row.keys() == set(registry.TOOLS["microtomy_queue"].fields) for row in rows)
    assert [row["cut_again"] for row in rows] == [False, False, True]
    assert rows[1]["part"] == "A" and rows[1]["number"] == case.number
    assert rows[1]["url"] == f"{ISSUER}/histology/cases/{case.pk}/slides/"
    # The case's receipt, in the laboratory's time zone (not the block's own received flag).
    assert rows[1]["received_at"] == timezone.localtime(case.received_at).isoformat()
    text = answer_text(result)
    assert case.patient.number not in text and all(value not in text for value in NEVER)
    assert Activity.objects.get(operation="microtomy_queue").row_count == 3

    first_slides = call(worker, "microtomy_queue", {"waiting": "first_slides"})
    assert [row["block"] for row in first_slides["structuredContent"]["items"]] == [
        f"{case.number}-A1",
        f"{case.number}-A2",
    ]
    again = call(worker, "microtomy_queue", {"waiting": "cutting_again"})
    assert [row["block"] for row in again["structuredContent"]["items"]] == [f"{ready.number}-A1"]
    assert call(worker, "microtomy_queue", {"waiting": "anything"})["isError"] is True
    assert not AccessRecord.objects.exists()


def test_the_worklist_lists_the_pathologists_own_cases_ready_first(
    worker,
    three_cases,
    signer,
    supervisor,
    make_user,  # noqa: F405
):
    from signout.services import assign_case

    first, ready, older = three_cases
    assign_case(actor=supervisor, case_id=first.pk, pathologist=signer.pk, seen=None)
    colleague = make_user("colleague", "pathologist")
    assign_case(actor=supervisor, case_id=older.pk, pathologist=colleague.pk, seen=None)

    result = call(worker, "read_worklist")
    rows = result["structuredContent"]["items"]
    assert [row["number"] for row in rows] == [ready.number, first.number]
    assert all(row.keys() == set(registry.TOOLS["read_worklist"].fields) for row in rows)
    assert [row["group"] for row in rows] == ["Ready for review", "Still in histology"]
    assert rows[0]["stage"] == "Ready for review"
    assert rows[1]["patient_number"] == first.patient.number
    assert rows[1]["url"] == f"{ISSUER}/review/cases/{first.pk}/"
    assert all(value not in answer_text(result) for value in NEVER)
    recorded = Activity.objects.get(operation="read_worklist")
    assert recorded.row_count == 2 and recorded.classes == [Disclosure.CASE_WORK]
    assert not AccessRecord.objects.exists()
    assert _numbers(call(worker, "read_worklist", {"group": "histology"})) == [first.number]
    assert _numbers(call(worker, "read_worklist", {"group": "further_work"})) == []


def test_only_a_pathologist_is_offered_or_given_the_worklist(
    allowed,
    signer,
    supervisor,
    make_user,  # noqa: F405
):
    desk = make_user("desk", "client_services")
    resolved = clients.resolve(ID, base.current_policy())
    offered = registry.offer(desk, base.current_policy(), resolved)
    assert "read_worklist" not in offered.case_tools
    assert "grossing_queue" in offered.case_tools
    assert registry.offer(signer, base.current_policy(), resolved).case_tools == (
        registry.CASE_TOOLS
    )

    # A connection approved while the account held the role loses the look-up with the role.
    connection = case_connection(signer, allowed)
    token = bearer(connection)
    assert "read_worklist" in names(token)
    signer.groups.add(Group.objects.get_or_create(name="client_services")[0])
    signer.groups.remove(Group.objects.get(name="pathologist"))
    assert "read_worklist" not in names(token)
    assert "read_worklist" not in call(token, "whoami")["structuredContent"]["lookups"]
    reply = _modern(
        token,
        "tools/call",
        params={"name": "read_worklist"},
        headers={"Mcp-Name": "read_worklist"},
    )
    assert reply.json()["error"]["code"] == -32602
    # The handler checks again: a role that reads the lists but holds no worklist of its own, and
    # a role that does not read them.
    for account in (supervisor, desk):
        context = Context(account, registry.CASE_TOOLS, connection.pk)
        with pytest.raises(PermissionDenied):
            registry.TOOLS["read_worklist"].handler(context, {"offset": 0, "limit": 50})


# --- Stopping -----------------------------------------------------------------------------------


def names(token):
    return [tool["name"] for tool in _modern(token, "tools/list").json()["result"]["tools"]]


def test_case_work_stops_at_the_next_call_once_the_assistant_no_longer_allows_it(
    worker,
    allowed,
    case,  # noqa: F405
):
    assert set(registry.CASE_TOOLS) <= set(names(worker))
    lookups = call(worker, "whoami")["structuredContent"]["lookups"]
    assert lookups[-len(registry.CASE_TOOLS) :] == list(registry.CASE_TOOLS)
    # Changed outside the service (which would end the connection): each call checks again.
    Registration.objects.filter(pk=allowed.pk).update(case_work=False)
    assert names(worker) == list(registry.BASE_TOOLS)
    reply = _modern(
        worker,
        "tools/call",
        params={"name": "open_case", "arguments": {"case_number": case.number}},
        headers={"Mcp-Name": "open_case"},
    )
    assert reply.json()["error"]["code"] == -32602
    assert not AccessRecord.objects.exists()


def test_a_connection_not_approved_for_case_work_never_reaches_it(allowed, signer):  # noqa: F405
    connection = case_connection(signer, allowed, case_work=False)
    assert names(bearer(connection)) == list(registry.BASE_TOOLS)
    # The approval is fixed in the database: it never gains case work, and one by document never.
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        Connection.objects.filter(pk=connection.pk).update(case_work=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        connect(signer, None, case_work=True)


# --- Declarations -------------------------------------------------------------------------------


def test_a_list_of_rows_declares_each_field_one_level_deep():
    with pytest.raises(ValueError):
        Field("Parts", Disclosure.CASE_WORK, "rows")
    with pytest.raises(ValueError):
        Field("Parts", Disclosure.CASE_WORK, fields={"letter": Field("Letter", "case_work")})
    inner = Field("Parts", Disclosure.CASE_WORK, "rows", fields={"a": Field("A", "case_work")})
    with pytest.raises(ValueError):
        Field("Nested", Disclosure.CASE_WORK, "rows", fields={"parts": inner})
    with pytest.raises(ValueError):
        Field("Parts", Disclosure.CASE_WORK, "rows", fields={"a": Field("A", Disclosure.SETUP)})
    tool = Tool("t", "T", "T.", {}, {"parts": inner}, lambda c, a: None, case_work=True)
    with pytest.raises(ValueError):
        tool.project(Result({"parts": [{"a": "x", "b": "y"}]}))
    with pytest.raises(ValueError):
        tool.project(Result({"parts": [{"a": "x"}] * (NESTED_LIMIT + 1)}))
    assert tool.project(Result({"parts": []})) == ({"parts": []}, ())
    assert tool.project(Result({"parts": [{"a": "x"}]}))[1] == (Disclosure.CASE_WORK,)


def test_case_work_look_ups_return_case_work_only():
    with pytest.raises(ValueError):
        Tool("t", "T", "T.", {}, {"a": Field("A", Disclosure.SETUP)}, None, case_work=True)
    for fields in (
        {"a": Field("A", Disclosure.CASE_WORK)},
        {"a": Field("A", Disclosure.SETUP), "b": Field("B", Disclosure.CASE_WORK)},
    ):
        with pytest.raises(ValueError):
            Tool("t", "T", "T.", {}, fields, None)
    for tool in case_lookups.TOOLS:
        assert tool.case_work and tool.describe()["inputSchema"]["additionalProperties"] is False


# --- The Assistant access page ------------------------------------------------------------------


def test_the_settings_page_shows_case_work_and_its_agreement(client, admin, enabled):
    client.force_login(admin)
    page = client.get(reverse("assistants:settings"))
    assert "Case work: off. No assistant has case work switched on." in page.text
    assert "Case work (patient information):" in page.text
    register(admin, agreement=STATEMENT, case_work=True)
    page = client.get(reverse("assistants:settings"))
    assert "Case work: only connections a person approved for it, through Example reader." in (
        page.text
    )
    assert f"Agreement recorded by {admin.username}" in page.text
    form = client.get(reverse("assistants:client-edit", args=[Registration.objects.get().pk]))
    assert 'name="agreement"' in form.text and 'name="case_work"' in form.text


def test_published_patterns_match_the_whole_value_as_the_server_checks_it():
    """JSON Schema patterns search anywhere in a value unless anchored; the server matches whole."""
    for tool in registry.TOOLS.values():
        for spec in tool.input_schema["properties"].values():
            if "pattern" in spec:
                assert spec["pattern"].startswith("^") and spec["pattern"].endswith("$")
