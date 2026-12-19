"""A case's clinical age at collection and a part's container label through an assistant
(docs/assistant-access.md#patient-identity): under patient identity, one value of one case to a
call on the terms of the case's page, each value sent recorded as the page records it and marked
with the assistant. Synthetic records only."""

import json

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied

from accounts.roles import PATIENT_CAPABILITY
from assistants import patient_lookups, registry
from assistants.models import Activity, Connection, Disclosure
from assistants.schema import Context
from cases.models import Part
from cases.services import accession_case
from cases.views import AGE_UNAVAILABLE
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures

from .test_case_work import admin as admin
from .test_case_work import allowed as allowed
from .test_case_work import answer_text, case_connection, names
from .test_case_work import consultation_args as consultation_args
from .test_case_work import consultation_type as consultation_type
from .test_case_work import enabled as enabled
from .test_case_work import receiving_location as receiving_location
from .test_case_work import referring_lab as referring_lab
from .test_case_work import referring_pathologist as referring_pathologist
from .test_case_work import referring_site as referring_site
from .test_lookups import call
from .test_patient_identity import identity_connection
from .test_patient_identity import naming as naming
from .test_patient_identity import revealer as revealer
from .test_transport import _modern, bearer

pytestmark = pytest.mark.django_db
LABEL = "Invented Label Qqcasegiven"
NEW_TOOLS = ("read_collection_age", "read_container_label")


def age(token, case):
    return call(token, "read_collection_age", {"case_number": case.number})


def label(token, case, part="A"):
    return call(token, "read_container_label", {"case_number": case.number, "part": part})


def refused_by_protocol(token, name, arguments):
    reply = _modern(
        token,
        "tools/call",
        params={"name": name, "arguments": arguments},
        headers={"Mcp-Name": name},
    )
    return reply.json()["error"]["code"] == -32602


def refusal(result):
    assert result["isError"] is True
    return answer_text(result)


def assert_marked(records, user, patient_id):
    connection = Connection.objects.get()
    for record in records:
        assert (record.account_id, record.capacity) == (user.pk, AccessCapacity.LABORATORY)
        assert record.assistant_connection_id == connection.pk
        assert record.patient_at_read_id == patient_id
        assert record.emergency_use_id is None


@pytest.fixture
def labelled(accessioner, accession_args):  # noqa: F405
    """A case of one part whose container was labelled when it arrived (invented)."""
    args = accession_args()
    args["parts"][0]["container_label"] = LABEL
    return accession_case(actor=accessioner, **args)


# --- The clinical age at collection --------------------------------------------------------------


def test_the_clinical_age_at_collection_is_revealed_and_recorded(
    revealer,
    case,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    from patients.ages import Age

    case.refresh_from_db()
    expected = str(Age(case.age_value, case.age_unit, case.age_estimated))
    result = call(revealer, "read_collection_age", {"case_number": case.number.lower()})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "number": case.number,
        "demonstration": False,
        "patient_number": case.patient.number,
        "lines": [expected],
        "url": f"https://lab.example/cases/{case.pk}/",
    }
    assert expected.endswith(" years") and json.loads(answer_text(result)) == data
    # Only the age: no date of birth, no name.
    assert "1970" not in answer_text(result) and "Zzcasefamily" not in answer_text(result)

    records = AccessRecord.objects.order_by("kind")
    assert [(r.kind, r.object_type, r.object_id) for r in records] == [
        (AccessKind.RECORD, "cases.case", str(case.pk)),
        (AccessKind.REVEALED, "patients.patient", str(case.patient_id)),
    ]
    assert_marked(records, viewer_signer, case.patient_id)
    recorded = Activity.objects.get(operation="read_collection_age")
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]
    assert expected not in json.dumps(list(Activity.objects.values()), default=str)


def test_a_case_without_an_age_at_collection_sends_and_records_no_value(
    revealer,
    accessioner,  # noqa: F405
    accession_args,  # noqa: F405
    supervisor,  # noqa: F405
    female,  # noqa: F405
):
    from patients.models import Patient
    from patients.services import create_patient

    facts = create_patient(actor=supervisor, sex=female, family_name="Zznobirthdate")
    case = accession_case(
        actor=accessioner, **accession_args(patient=Patient.objects.get(pk=facts.pk))
    )
    data = age(revealer, case)["structuredContent"]
    assert data["lines"] == []
    assert list(AccessRecord.objects.values_list("kind", flat=True)) == [AccessKind.RECORD]
    assert Activity.objects.get(operation="read_collection_age").classes == [Disclosure.CASE_WORK]


def test_an_unavailable_clinical_age_is_answered_and_recorded_as_the_page_does(
    revealer,
    accessioner,  # noqa: F405
    accession_args,  # noqa: F405
    female,  # noqa: F405
):
    from datetime import date

    from patients.services import create_patient

    # A date of birth after the collection day: an age range, but no clinical age (cases tests).
    born = create_patient(
        actor=accessioner, sex=female, family_name="Zzlaterbirth", birth_date=date(2025, 3, 15)
    )
    case = accession_case(
        actor=accessioner, **accession_args(patient=born, collected_on=date(2025, 1, 1))
    )
    assert case.__class__.objects.get(pk=case.pk).age_range_upper_years == 1
    data = age(revealer, case)["structuredContent"]
    assert data["lines"] == [AGE_UNAVAILABLE]
    assert sorted(AccessRecord.objects.values_list("kind", flat=True)) == sorted(
        [AccessKind.RECORD, AccessKind.REVEALED]
    )
    recorded = Activity.objects.get(operation="read_collection_age")
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]


def test_a_cancelled_case_still_reveals_its_age_and_labels_as_its_page_does(
    revealer,
    labelled,
    accessioner,  # noqa: F405
):
    from cases.tests.issued import cancel_case

    from .helpers import REASON

    cancel_case(actor=accessioner, case_id=labelled.pk, reason=REASON)
    assert age(revealer, labelled)["structuredContent"]["lines"]
    assert label(revealer, labelled)["structuredContent"]["lines"] == [LABEL]


# --- A part's container label --------------------------------------------------------------------


def test_a_container_label_is_revealed_and_recorded_against_its_part(
    revealer,
    labelled,
    viewer_signer,  # noqa: F405
):
    part = Part.objects.get(case=labelled)
    result = call(revealer, "read_container_label", {"case_number": labelled.number, "part": "a"})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "number": labelled.number,
        "demonstration": False,
        "patient_number": labelled.patient.number,
        "part": "A",
        "lines": [LABEL],
        "url": f"https://lab.example/cases/{labelled.pk}/",
    }
    records = AccessRecord.objects.order_by("kind")
    assert [(r.kind, r.object_type, r.object_id) for r in records] == [
        (AccessKind.RECORD, "cases.case", str(labelled.pk)),
        (AccessKind.REVEALED, "cases.part", str(part.pk)),
    ]
    assert_marked(records, viewer_signer, labelled.patient_id)
    recorded = Activity.objects.get(operation="read_container_label")
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]
    assert LABEL not in json.dumps(list(Activity.objects.values()), default=str)


def test_a_part_without_a_label_sends_and_records_no_value(revealer, case):  # noqa: F405
    data = label(revealer, case, "B")["structuredContent"]
    assert (data["part"], data["lines"]) == ("B", [])
    assert list(AccessRecord.objects.values_list("kind", flat=True)) == [AccessKind.RECORD]


def test_an_unknown_case_or_part_reveals_nothing(revealer, labelled):
    missing = labelled.number[:-1] + ("1" if labelled.number[-1] != "1" else "2")
    unknown = labelled.__class__(number=missing)
    assert refusal(label(revealer, unknown)) == patient_lookups.NOT_FOUND
    assert refusal(age(revealer, unknown)) == patient_lookups.NOT_FOUND
    assert refusal(label(revealer, labelled, "Z")) == patient_lookups.NO_PART
    for arguments in (
        {"case_number": labelled.number},
        {"part": "A"},
        {"case_number": labelled.number, "part": "A1"},
        {"case_number": labelled.number, "part": "A", "detail": "name"},
    ):
        assert call(revealer, "read_container_label", arguments)["isError"] is True
    assert call(revealer, "read_collection_age", {})["isError"] is True
    assert not AccessRecord.objects.exists()


def test_a_consultation_cases_part_has_no_label_to_reveal(
    revealer,
    accessioner,  # noqa: F405
    consultation_args,
):
    case = accession_case(actor=accessioner, **consultation_args())
    assert refusal(label(revealer, case)) == patient_lookups.CONSULTATION
    assert not AccessRecord.objects.exists()


# --- Who reaches them ----------------------------------------------------------------------------


def test_only_a_connection_approved_for_patient_identity_with_the_capability_reveals_them(
    naming,
    viewer_signer,  # noqa: F405
    labelled,
):
    token = bearer(case_connection(viewer_signer, naming))
    arguments = {"case_number": labelled.number, "part": "A"}
    for name in NEW_TOOLS:
        assert name not in names(token)
        assert refused_by_protocol(token, name, arguments)
    viewer_signer.user_permissions.remove(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    for name in NEW_TOOLS:
        tool = registry.TOOLS[name]
        assert not tool.usable_by(viewer_signer)
        # The handler checks again, whatever lists it.
        with pytest.raises(PermissionDenied):
            tool.handler(Context(viewer_signer, (), 1), arguments)
    assert not AccessRecord.objects.exists()


def test_a_connection_approved_before_they_existed_never_gains_them(
    naming,
    viewer_signer,  # noqa: F405
    labelled,
):
    earlier = [name for name in registry.TOOLS if name not in NEW_TOOLS]
    token = bearer(identity_connection(viewer_signer, naming, tools=earlier))
    assert "read_case_patient" in names(token)
    for name in NEW_TOOLS:
        assert name not in names(token)
        assert refused_by_protocol(token, name, {"case_number": labelled.number, "part": "A"})
    assert not AccessRecord.objects.exists()


def test_they_are_one_case_patient_identity_look_ups():
    assert set(NEW_TOOLS) <= set(registry.PATIENT_TOOLS)
    for name, required in zip(NEW_TOOLS, (["case_number"], ["case_number", "part"]), strict=True):
        tool = registry.TOOLS[name]
        assert tool.patient_identity and tool.case_work
        assert not tool.many and not tool.clinical_text
        assert tool.describe()["inputSchema"]["required"] == required
        assert tool.fields["lines"].disclosure == Disclosure.PATIENT_IDENTITY
        assert all(
            field.disclosure == Disclosure.CASE_WORK
            for key, field in tool.fields.items()
            if key != "lines"
        )
