"""Finding a patient through an assistant (docs/assistant-access.md#patient-identity): under
patient identity, one patient by patient number or by the exact value of an identifier, never by a
name, each match an access record marked with the assistant, and nothing sent or recorded when the
value matches more than one patient. Synthetic records only."""

import json

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied

from accounts.roles import PATIENT_CAPABILITY
from assistants import patient_lookups, registry
from assistants.models import Activity, Connection, Disclosure
from assistants.schema import Context
from clients.models import IdentifierScheme
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures

from .test_case_work import admin as admin
from .test_case_work import allowed as allowed
from .test_case_work import answer_text, case_connection, names
from .test_case_work import enabled as enabled
from .test_lookups import call
from .test_patient_identity import identity_connection
from .test_patient_identity import naming as naming
from .test_patient_identity import revealer as revealer
from .test_transport import _modern, bearer

pytestmark = pytest.mark.django_db


def find(token, value, **more):
    return call(token, "find_patient", {"value": value, **more})


def refused_by_protocol(token, value):
    reply = _modern(
        token,
        "tools/call",
        params={"name": "find_patient", "arguments": {"value": value}},
        headers={"Mcp-Name": "find_patient"},
    )
    return reply.json()["error"]["code"] == -32602


def refusal(result):
    assert result["isError"] is True
    return answer_text(result)


@pytest.fixture
def health(db):
    return IdentifierScheme.objects.create(
        kind="patient", code="HEALTH", name="Example health number"
    )


@pytest.fixture
def namesake(supervisor, female, health):  # noqa: F405
    """Another patient, holding the same value as `identified` under another scheme."""
    from patients.services import add_identifier, create_patient

    facts = create_patient(actor=supervisor, sex=female, family_name="Zzothersake")
    add_identifier(
        actor=supervisor,
        patient_id=facts.pk,
        scheme=health.pk,
        value=IDENTIFIER_VALUE,  # noqa: F405
    )
    return facts


def assert_marked(record, user):
    assert (record.account_id, record.capacity) == (user.pk, AccessCapacity.LABORATORY)
    assert record.assistant_connection_id == Connection.objects.get().pk
    assert record.emergency_use_id is None


def test_a_patient_number_finds_the_patient_and_is_recorded_as_a_read(
    revealer,
    patient,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    typed = "pt " + patient.number.removeprefix("PT-").lstrip("0").lower()
    result = find(revealer, typed)
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data == {
        "patient_number": patient.number,
        "demonstration": False,
        "sex": "Female",
        "age_range": data["age_range"],
        "active": True,
        "by_number": True,
        "schemes": [],
        "url": f"https://lab.example/patients/{patient.pk}/",
    }
    assert data["age_range"] and "1970" not in answer_text(result)
    assert json.loads(answer_text(result)) == data
    assert "Zzcasefamily" not in answer_text(result)

    record = AccessRecord.objects.get()
    assert (record.kind, record.object_type, record.object_id) == (
        AccessKind.RECORD,
        "patients.patient",
        str(patient.pk),
    )
    assert record.patient_at_read_id == patient.pk
    assert_marked(record, viewer_signer)
    # A match by number sends no identity: the call keeps the class of what it sent.
    assert Activity.objects.get(operation="find_patient").classes == [Disclosure.CASE_WORK]


def test_an_identifier_value_finds_its_holder_and_is_recorded_as_found(
    revealer,
    identified,  # noqa: F405
    viewer_signer,  # noqa: F405
):
    result = find(revealer, IDENTIFIER_VALUE.lower().replace("-", " "))  # noqa: F405
    data = result["structuredContent"]
    assert data["patient_number"] == identified.number
    assert (data["by_number"], data["schemes"]) == (False, ["Medical record number"])
    assert IDENTIFIER_VALUE not in answer_text(result)  # noqa: F405

    record = AccessRecord.objects.get()
    assert (record.kind, record.object_type, record.object_id) == (
        AccessKind.FOUND,
        "patients.patient",
        str(identified.pk),
    )
    assert_marked(record, viewer_signer)
    recorded = Activity.objects.get(operation="find_patient")
    assert recorded.classes == [Disclosure.CASE_WORK, Disclosure.PATIENT_IDENTITY]
    # The call's own record never holds what was searched for.
    assert IDENTIFIER_VALUE not in json.dumps(list(Activity.objects.values()), default=str)  # noqa: F405


def test_a_scheme_by_code_or_name_narrows_the_search_and_no_longer_matches_a_number(
    revealer,
    identified,  # noqa: F405
    health,
):
    for scheme in ("mrn", "Medical Record Number"):
        data = find(revealer, IDENTIFIER_VALUE, scheme=scheme)["structuredContent"]  # noqa: F405
        assert data["schemes"] == ["Medical record number"]
    assert refusal(find(revealer, IDENTIFIER_VALUE, scheme="HEALTH")) == (  # noqa: F405
        patient_lookups.NO_PATIENT
    )
    assert refusal(find(revealer, identified.number, scheme="MRN")) == patient_lookups.NO_PATIENT
    assert AccessRecord.objects.count() == 2
    assert refusal(find(revealer, IDENTIFIER_VALUE, scheme="NOPE")) == patient_lookups.NO_SCHEME  # noqa: F405
    assert AccessRecord.objects.count() == 2


def test_a_value_several_patients_hold_sends_and_records_nothing(
    revealer,
    identified,  # noqa: F405
    namesake,
):
    assert refusal(find(revealer, IDENTIFIER_VALUE)) == patient_lookups.SEVERAL  # noqa: F405
    assert not AccessRecord.objects.exists()
    assert not Activity.objects.get(operation="find_patient").classes
    # Naming the scheme finds the one holder.
    data = find(revealer, IDENTIFIER_VALUE, scheme="HEALTH")["structuredContent"]  # noqa: F405
    assert data["patient_number"] == namesake.number


def test_a_name_or_part_of_a_value_finds_nothing(revealer, identified):  # noqa: F405
    for value in ("Zzcasefamily", "Qqcasegiven Zzcasefamily", IDENTIFIER_VALUE[:-1], "PT-"):  # noqa: F405
        assert refusal(find(revealer, value)) == patient_lookups.NO_PATIENT
    for arguments in ({}, {"value": "x" * 61}, {"value": identified.number, "name": "Zz"}):
        assert call(revealer, "find_patient", arguments)["isError"] is True
    assert not AccessRecord.objects.exists()


def test_an_inactive_patient_is_found_as_inactive(revealer, patient, supervisor):  # noqa: F405
    from patients.services import set_patient_status

    set_patient_status(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        is_active=False,
        reason="Recorded twice by mistake",
    )
    assert find(revealer, patient.number)["structuredContent"]["active"] is False


def test_only_a_connection_approved_for_patient_identity_with_the_capability_finds_one(
    naming,
    viewer_signer,  # noqa: F405
    patient,  # noqa: F405
):
    token = bearer(case_connection(viewer_signer, naming))
    assert "find_patient" not in names(token)
    assert refused_by_protocol(token, patient.number)
    viewer_signer.user_permissions.remove(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    tool = registry.TOOLS["find_patient"]
    assert not tool.usable_by(viewer_signer)
    # The handler checks again, whatever lists it.
    with pytest.raises(PermissionDenied):
        tool.handler(Context(viewer_signer, (), 1), {"value": patient.number})
    assert not AccessRecord.objects.exists()


def test_a_connection_approved_before_it_existed_never_gains_it(
    naming,
    viewer_signer,  # noqa: F405
    case,  # noqa: F405
):
    earlier = [name for name in registry.TOOLS if name != "find_patient"]
    token = bearer(identity_connection(viewer_signer, naming, tools=earlier))
    assert "read_case_patient" in names(token) and "find_patient" not in names(token)
    assert refused_by_protocol(token, case.patient.number)
    assert not AccessRecord.objects.exists()


def test_it_is_a_one_patient_patient_identity_look_up():
    tool = registry.TOOLS["find_patient"]
    assert tool.patient_identity and tool.case_work and not tool.many and not tool.clinical_text
    assert tool.describe()["inputSchema"]["required"] == ["value"]
    assert set(tool.describe()["inputSchema"]["properties"]) == {"value", "scheme"}
    assert tool.fields["schemes"].disclosure == Disclosure.PATIENT_IDENTITY


@pytest.fixture
def number_holder(supervisor, female, health, patient):  # noqa: F405
    """Another patient holding `patient`'s number as an identifier from an earlier system."""
    from patients.services import add_identifier, create_patient

    facts = create_patient(actor=supervisor, sex=female, family_name="Zzearliersystem")
    add_identifier(actor=supervisor, patient_id=facts.pk, scheme=health.pk, value=patient.number)
    return facts


def test_a_patient_number_wins_over_another_patients_identifier_and_a_scheme_finds_that(
    revealer,
    patient,  # noqa: F405
    number_holder,
):
    data = find(revealer, patient.number)["structuredContent"]
    assert (data["patient_number"], data["by_number"], data["schemes"]) == (
        patient.number,
        True,
        [],
    )
    data = find(revealer, patient.number, scheme="HEALTH")["structuredContent"]
    assert (data["patient_number"], data["by_number"]) == (number_holder.number, False)
    assert data["schemes"] == ["Example health number"]
    assert [r.kind for r in AccessRecord.objects.order_by("id")] == [
        AccessKind.RECORD,
        AccessKind.FOUND,
    ]


def test_a_blank_scheme_is_any_scheme_and_a_retired_one_still_narrows(
    revealer,
    identified,  # noqa: F405
    mrn,  # noqa: F405
):
    assert find(revealer, IDENTIFIER_VALUE, scheme=" ")["structuredContent"]["schemes"] == [  # noqa: F405
        "Medical record number"
    ]
    IdentifierScheme.objects.filter(pk=mrn.pk).update(is_active=False)
    for scheme in ("MRN", "medical record number"):
        data = find(revealer, IDENTIFIER_VALUE, scheme=scheme)["structuredContent"]  # noqa: F405
        assert data["schemes"] == ["Medical record number"]


def test_an_inactive_identifier_finds_nothing(revealer, identified):  # noqa: F405
    from patients.models import PatientIdentifier

    PatientIdentifier.objects.filter(patient=identified).update(is_active=False)
    assert refusal(find(revealer, IDENTIFIER_VALUE)) == patient_lookups.NO_PATIENT  # noqa: F405
    assert not AccessRecord.objects.exists()


def test_a_patient_matched_by_number_and_identifier_is_answered_by_number_alone(
    revealer,
    identified,  # noqa: F405
    supervisor,  # noqa: F405
    health,
):
    from patients.services import add_identifier

    add_identifier(
        actor=supervisor, patient_id=identified.pk, scheme=health.pk, value=identified.number
    )
    data = find(revealer, identified.number)["structuredContent"]
    assert (data["by_number"], data["schemes"]) == (True, [])
    assert list(AccessRecord.objects.values_list("kind", flat=True)) == [AccessKind.RECORD]
    assert Activity.objects.get(operation="find_patient").classes == [Disclosure.CASE_WORK]
