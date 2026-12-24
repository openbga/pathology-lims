"""What leaves the patients app (review rounds 2 and 3, R01, R05, R18): structural checks that walk
the whole surface rather than the cases one at a time, with the boundary gate the review's round 3
acceptance wrote (test_patient_data_carriers_are_detected, test_patient_interfaces_give_only_
authorized_facts, test_patient_pages_give_each_reader_only_its_facts and test_patient_error_reports_
withhold_identifying_content).

The rule (R01): an answer the app gives another app, a general helper, a template or any caller,
by a return value or an exception, holds only the facts its recipient may use: never a Patient, a
PatientIdentifier, a PatientCorrection, a queryset or manager of one, or a marked value, unless the
reader holds a role and the capability, any confirmation covers the read and the answer carries its
access record. Here every public function of patients.services, patients.selectors and
patients.history is called on a fresh record as staff with and without the permission, each with
the outcome it should have (a result, a duplicate notice or a refusal: an unexpected exception
fails), and what it hands back is walked with the gate's own detector (carrier_issues). Every page,
method and reader is walked by the pages gate, which inspects each context layer and what the
general helpers receive.

R05: every function of the app that can hold a patient's details is wrapped, innermost, in
sensitive_variables, so a deployment's error report shows none of its variables; every patient
view wears handles_patient_information. The error reports themselves are walked by the error
reports gate.

R18: a demonstration record is marked wherever a page shows its number.
"""

import dataclasses
import inspect
from datetime import date
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags
from django.views.debug import get_exception_reporter_filter

from accounts.models import User
from patients import history, selectors, services, urls
from patients.models import Patient, PatientCorrection
from patients.selectors import CasePatient, IdentifierFacts, PatientFacts

from .support import FAMILY, IDENTIFIER, MARKED_TEXT, record_patient
from .test_patient_data_carriers_are_detected import carrier_issues

pytestmark = pytest.mark.django_db


# --- The walk: the gate's detector -------------------------------------------------------------


def leaks(value, path="value"):
    """Every place in `value` where a patient record, a queryset or manager of one, or a marked
    value is (the boundary gate's carrier_issues, with this app's marked test values)."""
    return carrier_issues(value, markers=MARKED_TEXT, path=path)


def test_the_walk_finds_what_it_looks_for(keeper, female):
    patient = record_patient(keeper, female)
    assert leaks(patient) and leaks(Patient.objects.all()) and leaks({"x": [patient]})
    assert leaks(FAMILY) and not leaks("PT-000001")
    assert leaks(Paginator(Patient.objects.all(), 5).page(1))
    assert not leaks(selectors.facts(patient)) and not leaks(Paginator([], 5).page(1))


def public(module):
    return {
        name
        for name, member in inspect.getmembers(module, inspect.isfunction)
        if member.__module__ == module.__name__ and not name.startswith("_")
    }


@pytest.fixture
def world(keeper, female, mrn):
    """A patient with an identifier and a correction (revision 2)."""
    patient = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    services.update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Spelling",
        family_name="Zzcorrected",
    )
    return {"patient": Patient.objects.get(pk=patient.pk), "mrn": mrn, "female": female}


# --- R01: services ------------------------------------------------------------------------------


def service_call(name, world, actor):
    patient, mrn, female = world["patient"], world["mrn"], world["female"]
    identifier = patient.identifiers.get()

    def second_patient():
        """Another patient, for the services that move a case from one patient to another."""
        return services.create_patient(actor=actor, sex=female, family_name="Zzsecond")

    calls = {
        "create_patient": lambda: services.create_patient(
            actor=actor, sex=female, family_name="Zznew", identifiers=[(mrn, "", IDENTIFIER)]
        ),
        "update_patient": lambda: services.update_patient(
            actor=actor, patient_id=patient.pk, expected_revision=2, reason="X", phone=""
        ),
        "set_patient_status": lambda: services.set_patient_status(
            actor=actor, patient_id=patient.pk, expected_revision=2, is_active=False, reason="X"
        ),
        "add_identifier": lambda: services.add_identifier(
            actor=actor, patient_id=patient.pk, scheme=mrn, issuer="Other", value="DEMO-ZZ-123456"
        ),
        "set_identifier_status": lambda: services.set_identifier_status(
            actor=actor,
            identifier_id=identifier.pk,
            expected_revision=1,
            is_active=False,
            reason="X",
        ),
        "correct_identifier": lambda: services.correct_identifier(
            actor=actor,
            identifier_id=identifier.pk,
            expected_revision=1,
            value="DEMO ZZ 778899",
            issuer="Example facility",
            reason="Spacing",
        ),
        "held_already": lambda: services.held_already(identifier),
        "read_confirmation": lambda: services.read_confirmation("not a token"),
        "hold_identifiers": lambda: services.hold_identifiers(),
        "hold_identifier_holders": lambda: services.hold_identifier_holders(
            actor=actor, identifiers=[(mrn, "", IDENTIFIER)]
        ),
        "hold_case_patient": lambda: services.hold_case_patient(
            actor=actor, patient_id=patient.pk, collected_on=date(2026, 12, 9)
        ),
        # The patient's revision is 2 (the correction above), the other patient's 1.
        "hold_patients_for_move": lambda: services.hold_patients_for_move(
            actor=actor,
            left_id=patient.pk,
            joined_id=second_patient().pk,
            collected_on=date(2026, 12, 9),
            left_revision=2,
            joined_revision=1,
            demonstration=False,
        ),
        "record_case_move": lambda: services.record_case_move(
            actor=actor,
            case_number="S26-000001",
            case_demonstration=False,
            left=CasePatient(patient.pk, patient.number, 2, female.pk, female.name, None, False),
            joined=CasePatient(
                (other := second_patient()).pk, other.number, 1, female.pk, female.name, None, False
            ),
            reason="Moved by mistake",
        ),
    }
    return calls[name]


# name: (what a keeper without the permission gets, what a keeper with it gets). A type, or None.
SERVICE_OUTCOMES = {
    "create_patient": (services.DuplicateIdentifier, services.DuplicateIdentifier),
    "update_patient": (PermissionDenied, PatientFacts),
    "set_patient_status": (PatientFacts, PatientFacts),
    "add_identifier": (IdentifierFacts, IdentifierFacts),
    "set_identifier_status": (PermissionDenied, IdentifierFacts),
    "correct_identifier": (PermissionDenied, IdentifierFacts),
    # Why it would repeat one the patient holds, or "": words that name no value.
    "held_already": (str, str),
    "read_confirmation": (None, None),
    "hold_identifiers": (None, None),
    "hold_identifier_holders": (None, None),
    "hold_case_patient": (CasePatient, CasePatient),
    # Both CasePatient facts (the patient left, the patient joined), as a pair.
    "hold_patients_for_move": (tuple, tuple),
    "record_case_move": (None, None),
}


def test_every_public_service_has_its_outcome_here():
    assert public(services) == set(SERVICE_OUTCOMES), "add the new public function to this walk"


@pytest.mark.parametrize("name", sorted(SERVICE_OUTCOMES))
@pytest.mark.parametrize("reader", ["keeper_without_grant", "keeper"])
def test_no_service_hands_back_a_patient_record(request, world, reader, name):
    actor = request.getfixturevalue(reader)
    expected = SERVICE_OUTCOMES[name][reader == "keeper"]
    try:
        result = service_call(name, world, actor)()
    except (PermissionDenied, services.DuplicateIdentifier) as exc:
        result = exc
    if expected is None:
        assert result is None, (name, type(result).__name__)
    else:
        assert type(result) is expected, (name, type(result).__name__)
    assert not leaks(result, name), leaks(result, name)


def test_a_duplicate_notice_carries_facts_only(world, keeper_without_grant):
    with pytest.raises(services.DuplicateIdentifier) as raised:
        services.create_patient(
            actor=keeper_without_grant,
            sex=world["female"],
            family_name="Zzother",
            identifiers=[(world["mrn"], "", IDENTIFIER)],
        )
    assert raised.value.holders and not leaks(raised.value, "notice")


# --- R01: selectors and the history -------------------------------------------------------------


def selector_call(name, world, reader):
    patient = world["patient"]
    calls = {
        "offered_schemes": lambda: list(selectors.offered_schemes()),
        "patient_schemes": lambda: list(selectors.patient_schemes()),
        "offered_patients": lambda: selectors.offered_patients(reader),
        "offered_patient": lambda: selectors.offered_patient(reader, patient.pk),
        "number_from": lambda: selectors.number_from(patient.number),
        "patient_by_number": lambda: selectors.patient_by_number(reader, patient.number),
        "find_patients": lambda: selectors.find_patients(reader, IDENTIFIER),
        "recorded_details": lambda: selectors.recorded_details(reader, patient.pk),
        # Row transformers of the app's own read path: what they return is a projection.
        "facts": lambda: selectors.facts(patient),
        "facts_rows": lambda: selectors.facts_rows(Patient.objects.all()),
        "recorded": lambda: selectors.recorded(patient),
        # Batch 3: the list of possible duplicates exists only for holders of the capability.
        "possible_duplicates": lambda: selectors.possible_duplicates(reader),
    }
    return calls[name]


# name: what a reader without the permission gets (a type checked on the result).
SELECTOR_OUTCOMES = {
    "offered_schemes": list,
    "patient_schemes": list,
    "offered_patients": list,
    "offered_patient": PatientFacts,
    "number_from": str,
    "patient_by_number": PatientFacts,
    "find_patients": selectors.FoundPatients,
    "recorded_details": PermissionDenied,
    "facts": PatientFacts,
    "facts_rows": list,
    "recorded": selectors.RecordedDetails,
    "possible_duplicates": PermissionDenied,
}


def test_every_public_selector_has_its_outcome_here():
    assert public(selectors) == set(SELECTOR_OUTCOMES), "add the new public function to this walk"


@pytest.mark.parametrize("name", sorted(SELECTOR_OUTCOMES))
@pytest.mark.parametrize("reader", ["billing", "keeper_without_grant"])
def test_no_selector_hands_a_reader_without_the_permission_a_patient_record(
    request, world, reader, name
):
    user = request.getfixturevalue(reader)
    try:
        result = selector_call(name, world, user)()
    except PermissionDenied as exc:
        result = exc
    assert type(result) is SELECTOR_OUTCOMES[name], (name, type(result).__name__)
    if isinstance(result, list):
        assert result and all(not isinstance(row, Patient) for row in result), name
    assert not leaks(result, name), leaks(result, name)


def test_the_reads_that_show_identifying_details_are_the_apps_own_and_refuse(
    world, billing, keeper_without_grant
):
    for reader in (billing, keeper_without_grant):
        with pytest.raises(PermissionDenied):
            selectors._find_by_name(reader, "Zz")
        with pytest.raises(PermissionDenied):
            selectors._identifier_rows(reader, world["patient"].pk)
        with pytest.raises(PermissionDenied):
            history._earlier_detail(reader, 1, "name")


def test_the_history_hands_out_text_only(world, billing, keeper):
    assert public(history) == {"patient_history", "correction_details"}
    for reader in (billing, keeper):
        entries = history.patient_history(reader, world["patient"].pk)
        assert entries and not leaks(entries, "history")
    with pytest.raises(PermissionDenied):
        history.patient_history(User.objects.create_user("no-role-x"), world["patient"].pk)


def test_the_list_paginator_keeps_no_queryset(client, world, billing):
    client.force_login(billing)
    page = client.get(reverse("patients:list")).context["page_obj"]
    assert not isinstance(page.paginator.object_list, QuerySet)
    assert page.paginator.count == 1 and page.paginator.num_pages == 1
    assert not leaks(page, "page")


# --- R05: error reports -------------------------------------------------------------------------


def innermost_is_sensitive(function):
    chain = [function]
    while hasattr(chain[-1], "__wrapped__"):
        chain.append(chain[-1].__wrapped__)
    return len(chain) > 1 and chain[-2].__code__.co_name == "sensitive_variables_wrapper"


def written(function, module):
    """Whether `function` is written in `module`'s source (not generated by a dataclass)."""
    try:
        return inspect.getsourcefile(inspect.unwrap(function)) == inspect.getsourcefile(module)
    except TypeError:
        return False


def functions_of(module):
    for name, member in vars(module).items():
        if inspect.isfunction(member) and member.__module__ == module.__name__:
            yield name, member
        elif inspect.isclass(member) and member.__module__ == module.__name__:
            if issubclass(member, (Exception,)) or dataclasses.is_dataclass(member):
                generated = {"__init__", "__eq__", "__hash__", "__setattr__", "__delattr__"}
            else:
                generated = set()
            generated |= {"__annotate__", "__annotate_func__"}  # Python's own annotations
            for attr, item in vars(member).items():
                target = item.fget if isinstance(item, property) else item
                if inspect.isfunction(target) and attr not in generated and written(target, module):
                    yield f"{name}.{attr}", target


def test_every_function_that_holds_details_is_hidden_from_error_reports():
    from patients import ages, forms, masking, seed, setup

    unwrapped = [
        f"{module.__name__}.{name}"
        for module in (services, selectors, history, forms, seed, setup, masking, ages)
        for name, function in functions_of(module)
        if not innermost_is_sensitive(function)
    ]
    assert not unwrapped, unwrapped
    from clients.models import identifier_key
    from core.audit import record_event, snapshot
    from core.patient_information import withhold

    for function in (identifier_key, record_event, snapshot, withhold):
        assert innermost_is_sensitive(function), function.__qualname__


def test_every_patient_view_hides_its_request_from_error_reports():
    for pattern in urls.urlpatterns:
        callback, wrapped = pattern.callback, False
        while callback is not None:
            wrapped = wrapped or getattr(callback, "handles_patient_information", False)
            callback = getattr(callback, "__wrapped__", None)
        assert wrapped, pattern.name


@override_settings(DEBUG=False)
def test_a_patient_request_hides_every_variable_and_value(client, world, keeper):
    client.force_login(keeper)
    response = client.post(reverse("patients:reveal", args=[world["patient"].pk, "name"]))
    request = response.wsgi_request
    reporter = get_exception_reporter_filter(request)
    frame = inspect.currentframe()
    shown = dict(reporter.get_traceback_frame_variables(request, frame))
    assert set(shown.values()) == {reporter.cleansed_substitute}


@override_settings(DEBUG=False)
def test_a_service_frame_shows_no_variable_outside_a_request(world, keeper, monkeypatch, rf):
    """The reviewer's proof, kept: the standard filter, during a successful correction."""
    request = rf.post("/synthetic-review/")
    original = services.record_event
    remains = []

    def record_and_check(**kwargs):
        frame = inspect.currentframe().f_back
        filtered = get_exception_reporter_filter(request).get_traceback_frame_variables(
            request, frame
        )
        remains.extend(name for name, value in filtered if "Zzfixed" in repr(value))
        return original(**kwargs)

    monkeypatch.setattr(services, "record_event", record_and_check)
    services.update_patient(
        actor=keeper,
        patient_id=world["patient"].pk,
        expected_revision=2,
        reason="Spelling",
        family_name="Zzfixed",
    )
    assert not remains, remains


# --- R18: a demonstration record is marked wherever its number is shown -------------------------


@pytest.fixture
def demo(monkeypatch):
    from .conftest import PASSWORD

    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", stdout=StringIO(), stderr=StringIO())
    return Patient.objects.get(family_name="Demo-Okonkwo", is_demonstration=True)


def main_text(response):
    page = response.content.decode()
    if "<main" in page:
        page = page[page.index("<main") : page.index("</main>")]
    return " ".join(strip_tags(page).split())


def test_every_page_that_shows_a_demonstration_number_marks_it(client, demo):
    from patients.services import update_patient

    supervisor = User.objects.get(username="demo_supervisor")
    update_patient(
        actor=supervisor, patient_id=demo.pk, expected_revision=demo.revision, reason="X", phone=""
    )
    identifier = demo.identifiers.filter(is_active=True).first()
    correction = PatientCorrection.objects.get(patient=demo)
    client.force_login(supervisor)
    pages = [
        ("list", "get", []),
        ("detail", "get", [demo.pk]),
        ("status", "get", [demo.pk]),
        ("identifier-add", "get", [demo.pk]),
        ("edit", "get", [demo.pk]),
        ("identifier-status", "get", [identifier.pk]),
        ("identifier-correct", "get", [identifier.pk]),
        ("reveal", "post", [demo.pk, "phone"]),
        ("identifier-reveal", "post", [identifier.pk]),
        ("correction-reveal", "post", [correction.pk, "phone"]),
    ]
    for name, method, args in pages:
        response = getattr(client, method)(reverse(f"patients:{name}", args=args))
        text = main_text(response)
        # Shown in the page's content with its number (the list marks each row: see
        # test_review_installation.test_seeded_patients_are_labelled_on_number_only_rows).
        assert response.status_code == 200 and demo.number in text, name
        assert "demonstration" in text.lower(), (name, text[:300])
    found = client.post(
        reverse("patients:find"), {"search": "identifier", "find-text": demo.number}
    )
    assert "Demonstration" in main_text(found)


def test_routine_registration_cannot_mark_a_record_as_a_demo_example(keeper, female):
    with pytest.raises(TypeError):
        services.create_patient(
            actor=keeper, sex=female, family_name="Example-Ordinary", demonstration=True
        )
    assert not Patient.objects.filter(is_demonstration=True).exists()
