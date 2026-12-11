"""Review round 1 of Patients and their identifiers (.local review report R01, R03, R04, R05, R14,
R15, R22): what reads return and record. The reviewer's proving tests, kept as regression tests,
with the cases next to each."""

import inspect

import pytest
from django.core.exceptions import PermissionDenied
from django.test import override_settings
from django.urls import reverse
from django.views.debug import get_exception_reporter_filter

from core.models import AccessKind, AccessRecord
from core.patient_information import fields_of, may_view
from patients.models import Patient
from patients.permissions import reading_may_see, require_viewer
from patients.selectors import (
    NamedPatient,
    PatientFacts,
    _find_by_name,
    find_patients,
    offered_patients,
    patient_by_number,
)
from patients.services import (
    DuplicateIdentifier,
    add_identifier,
    set_identifier_status,
    set_patient_status,
)

from .support import FAMILY, IDENTIFIER, MARKED, MARKED_TEXT, record_patient

pytestmark = pytest.mark.django_db
MARKED_NAMES = fields_of(Patient)


def no_marked(row):
    """`row` carries none of a patient's marked fields, loaded or not."""
    names = set(vars(row))
    if isinstance(row, Patient):
        names = set(row.__dict__) - {"_state"}
    return not (names & MARKED_NAMES)


def found(account, kind=AccessKind.FOUND, **target):
    return AccessRecord.objects.filter(account=account, kind=kind, **target)


# --- R01: lookups give the facts their reader may see ------------------------------------------


@pytest.mark.parametrize("lookup", ["number", "identifier"])
def test_accession_lookups_only_return_the_authorized_facts(billing, keeper, female, mrn, lookup):
    saved = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    row = (
        patient_by_number(billing, saved.number)
        if lookup == "number"
        else find_patients(billing, IDENTIFIER).by_identifier[0]
    )
    assert isinstance(row, PatientFacts) and row.pk == saved.pk
    assert no_marked(row)
    assert not any(value in str(vars(row)) for value in MARKED_TEXT)
    assert (row.number, row.sex, row.is_active) == (saved.number, female.name, True)
    assert row.age.endswith("years")  # billing's range, worked out from the date not returned
    assert "–" in row.age


def test_a_search_by_number_also_gives_facts(billing, keeper, female):
    saved = record_patient(keeper, female)
    result = find_patients(billing, saved.number.lower().replace("-", " "))
    assert result.by_number == (patient_by_number(billing, saved.number),)
    assert all(isinstance(row, PatientFacts) for row in result.patients)
    assert patient_by_number(billing, "PT-999999") is None
    assert patient_by_number(billing, "not a number") is None


def test_a_search_by_name_gives_named_rows_not_patients(keeper, female):
    saved = record_patient(keeper, female)
    rows, more = _find_by_name(keeper, FAMILY[:4])
    assert not more and len(rows) == 1
    (row,) = rows
    assert isinstance(row, NamedPatient) and row.facts.pk == saved.pk
    assert row.name == f"{FAMILY}, {MARKED['given_names']}"
    assert row.birth_date == MARKED["birth_date"]


def test_the_lookups_refuse_a_reader_without_a_role(make_user, portal, keeper, female):
    record_patient(keeper, female)
    for reader in (make_user("no-role", grant=True), portal):
        with pytest.raises(PermissionDenied):
            patient_by_number(reader, "PT-000001")
        with pytest.raises(PermissionDenied):
            find_patients(reader, IDENTIFIER)
        with pytest.raises(PermissionDenied):
            offered_patients(reader)
        with pytest.raises(PermissionDenied):
            _find_by_name(reader, FAMILY)


def test_active_patient_picker_has_an_actor_boundary(billing, keeper, female):
    assert {"user", "actor"} & set(inspect.signature(offered_patients).parameters)
    kept = record_patient(keeper, female)
    gone = record_patient(keeper, female, family_name="Zzgone")
    set_patient_status(
        actor=keeper, patient_id=gone.pk, expected_revision=1, is_active=False, reason="Twice"
    )
    offered = list(offered_patients(billing))
    assert [patient.pk for patient in offered] == [kept.pk]
    # What comes back is facts, never a patient: no marked column, the number to label a choice.
    assert isinstance(offered[0], PatientFacts) and no_marked(offered[0])
    assert offered[0].number == kept.number
    assert [patient.pk for patient in offered_patients(billing, [kept.pk, gone.pk])] == [kept.pk]


def test_templates_receive_only_the_documented_safe_projection(client, billing, keeper, female):
    record_patient(keeper, female)
    client.force_login(billing)
    response = client.get(reverse("patients:list"))
    assert response.status_code == 200
    row = response.context["page_obj"].object_list[0]
    assert isinstance(row, PatientFacts) and no_marked(row)


def test_the_patient_page_gives_its_template_facts_for_every_reader(
    client, billing, keeper, female
):
    patient = record_patient(keeper, female)
    for reader in (billing, keeper):
        client.force_login(reader)
        context = client.get(reverse("patients:detail", args=[patient.pk])).context
        assert isinstance(context["patient"], PatientFacts) and no_marked(context["patient"])


def test_a_case_keeps_exactly_the_documented_patient_facts(keeper, female):
    from datetime import date

    from django.db import transaction

    from patients.services import hold_case_patient

    patient = record_patient(keeper, female)
    with transaction.atomic():
        result = hold_case_patient(
            actor=keeper, patient_id=patient.pk, collected_on=date(2026, 12, 9)
        )
    assert (result.sex_id, result.sex) == (female.pk, female.name)
    assert set(vars(result)) == {
        "pk",
        "number",
        "revision",
        "sex_id",
        "sex",
        "age_estimated",
        "age_range_upper_years",
        "is_demonstration",
    }
    assert (result.age_estimated, result.age_range_upper_years) == (False, 65)


# --- R03: a recognized laboratory role -----------------------------------------------------------


def test_patient_viewer_policy_uses_a_recognized_laboratory_role(make_user):
    from accounts.roles import require_staff

    actor = make_user("review-group-member", "example-training", grant=True)
    with pytest.raises(PermissionDenied):
        require_staff(actor)
    with pytest.raises(PermissionDenied):
        require_viewer(actor)
    assert not may_view(actor)
    assert not reading_may_see({"example-training"}, {"view_patient_information"})
    assert reading_may_see({"pathologist"}, {"view_patient_information"})
    assert not reading_may_see({"pathologist"}, set())


def test_a_group_outside_the_roles_opens_no_reveal(client, make_user, keeper, female):
    patient = record_patient(keeper, female)
    member = make_user("group-only", "example-training", grant=True)
    client.force_login(member)
    assert client.get(reverse("patients:detail", args=[patient.pk])).status_code == 403
    assert client.post(reverse("patients:reveal", args=[patient.pk, "name"])).status_code == 403
    # With a laboratory role beside the group, the page and its reveals open.
    both = make_user("group-and-role", "example-training", "histotechnologist", grant=True)
    client.force_login(both)
    page = client.get(reverse("patients:detail", args=[patient.pk]))
    assert page.context["viewer"] is True
    assert client.post(reverse("patients:reveal", args=[patient.pk, "name"])).status_code == 200
    assert not AccessRecord.objects.filter(account=member).exists()


# --- R04: each patient a duplicate notice shows is noted as found ------------------------------


def test_duplicate_notice_attributes_each_existing_patient_it_displays(client, keeper, female, mrn):
    existing = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    client.force_login(keeper)
    response = client.post(
        reverse("patients:create"),
        {
            "sex": female.pk,
            "family_name": "Demo-Second",
            "identifier_scheme": mrn.pk,
            "identifier_value": IDENTIFIER,
        },
    )
    assert response.status_code == 200
    assert [row.number for row in response.context["holders"]] == [existing.number]
    assert Patient.objects.count() == 1
    assert found(keeper, object_type="patients.patient", object_id=str(existing.pk)).count() == 1


def test_every_duplicate_notice_notes_the_patients_it_shows(client, keeper, female, mrn):
    """Adding an identifier, reactivating a patient and reactivating an identifier show the same
    notice: each holder shown is noted once with that answer, and nothing more is saved."""
    holder = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    other = record_patient(keeper, female, family_name="Zzother")
    client.force_login(keeper)
    # Add an identifier another patient holds.
    response = client.post(
        reverse("patients:identifier-add", args=[other.pk]),
        {"scheme": mrn.pk, "issuer": "Example facility", "value": IDENTIFIER},
    )
    assert response.status_code == 200 and response.context["holders"][0].pk == holder.pk
    assert found(keeper, object_id=str(holder.pk)).count() == 1
    # Reactivate a patient whose identifier another active patient now holds.
    twin = record_patient(keeper, female, family_name="Zztwin")
    try:
        add_identifier(actor=keeper, patient_id=twin.pk, scheme=mrn, value=IDENTIFIER)
    except DuplicateIdentifier as exc:
        add_identifier(
            actor=keeper,
            patient_id=twin.pk,
            scheme=mrn,
            value=IDENTIFIER,
            confirm_duplicates=True,
            confirmation=exc.confirmation,
        )
    set_patient_status(
        actor=keeper, patient_id=twin.pk, expected_revision=1, is_active=False, reason="Check"
    )
    before = found(keeper, object_id=str(holder.pk)).count()
    response = client.post(
        reverse("patients:status", args=[twin.pk]), {"expected_revision": 2, "reason": "Back"}
    )
    assert response.status_code == 200 and response.context["holders"][0].pk == holder.pk
    assert found(keeper, object_id=str(holder.pk)).count() == before + 1
    # Reactivate an identifier another active patient holds.
    single = record_patient(keeper, female, family_name="Zzsingle")
    owned = add_identifier(actor=keeper, patient_id=single.pk, scheme=mrn, value="DEMO-OWN-1")
    set_identifier_status(
        actor=keeper, identifier_id=owned.pk, expected_revision=1, is_active=False, reason="X"
    )
    record_patient(keeper, female, [(mrn, "", "DEMO-OWN-1")], family_name="Zzlater")
    later = Patient.objects.get(family_name="Zzlater")
    response = client.post(
        reverse("patients:identifier-status", args=[owned.pk]),
        {"expected_revision": 2, "reason": "Back"},
    )
    assert response.status_code == 200 and response.context["holders"][0].pk == later.pk
    assert found(keeper, object_id=str(later.pk)).count() == 1


# --- R05: diagnostic reports hold no patient value ---------------------------------------------


@override_settings(DEBUG=False)
@pytest.mark.parametrize("action", ["create", "find", "name", "correct", "identifier", "status"])
def test_exception_reporting_redacts_patient_input(client, keeper, female, mrn, action):
    patient = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    client.force_login(keeper)
    if action == "create":
        response = client.post(
            reverse("patients:create"), {"sex": female.pk, **MARKED, "family_name": "Zznew"}
        )
        keys = {"family_name", "given_names", "phone", "birth_date"}
    elif action == "find":
        response = client.post(
            reverse("patients:find"), {"search": "identifier", "find-text": IDENTIFIER}
        )
        keys = {"find-text"}
    elif action == "name":
        response = client.post(
            reverse("patients:find"), {"search": "name", "name-family_name": FAMILY}
        )
        keys = {"name-family_name"}
    elif action == "correct":
        response = client.post(
            reverse("patients:edit", args=[patient.pk]),
            {**MARKED, "sex": female.pk, "family_name": "Zzfixed", "expected_revision": 1},
        )
        keys = {"family_name", "phone"}
    elif action == "identifier":
        response = client.post(
            reverse("patients:identifier-add", args=[patient.pk]),
            {"scheme": mrn.pk, "value": "DEMO-ZZ-SECOND"},
        )
        keys = {"value"}
    else:
        response = client.post(
            reverse("patients:status", args=[patient.pk]),
            {"expected_revision": 1, "reason": f"Recorded twice as {FAMILY}"},
        )
        keys = {"reason"}
    request = response.wsgi_request
    visible = get_exception_reporter_filter(request).get_post_parameters(request)
    assert {key for key in keys if visible.get(key) == request.POST.get(key)} == set()


# --- R14: the identifier status page is a recorded read ----------------------------------------


def test_masked_status_form_attributes_its_read(client, keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "Example facility", IDENTIFIER)])
    identifier = patient.identifiers.get()
    client.force_login(keeper)
    response = client.get(reverse("patients:identifier-status", args=[identifier.pk]))
    assert response.status_code == 200
    assert identifier.masked in response.content.decode()
    assert IDENTIFIER not in response.content.decode()
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()
    record = AccessRecord.objects.get(account=keeper, kind=AccessKind.RECORD)
    assert (record.object_type, record.object_id) == (
        "patients.patientidentifier",
        str(identifier.pk),
    )
    # A refused save draws the page again: another read. A save that redirects draws nothing.
    client.post(reverse("patients:identifier-status", args=[identifier.pk]), {"reason": ""})
    assert AccessRecord.objects.filter(account=keeper, kind=AccessKind.RECORD).count() == 2
    client.post(
        reverse("patients:identifier-status", args=[identifier.pk]),
        {"expected_revision": 1, "reason": "Wrong number"},
    )
    assert AccessRecord.objects.filter(account=keeper, kind=AccessKind.RECORD).count() == 2


def test_a_refused_identifier_status_page_records_nothing(client, keeper_without_grant, keeper):
    from catalog.models import SexValue
    from clients.models import IdentifierScheme

    sex = SexValue.objects.create(code="F", name="Female")
    scheme = IdentifierScheme.objects.create(kind="patient", code="MRN", name="Record number")
    patient = record_patient(keeper, sex, [(scheme, "", IDENTIFIER)])
    client.force_login(keeper_without_grant)
    identifier = patient.identifiers.get()
    response = client.get(reverse("patients:identifier-status", args=[identifier.pk]))
    assert response.status_code == 403 and not AccessRecord.objects.exists()


# --- R15: labels hold no part of a value --------------------------------------------------------


def test_object_labels_are_safe_without_knowing_the_reader(keeper, female, mrn):
    value = "DEMO-EXAMPLE-4928"
    patient = record_patient(keeper, female, [(mrn, "Example facility", value)])
    identifier = patient.identifiers.get()
    assert patient.number == str(patient)
    labels = {"str": str(identifier), "repr": repr(identifier)}
    assert not any(value in label for label in labels.values())
    assert {kind for kind, label in labels.items() if value[-4:] in label} == set()


# --- R22: a refused search does not write back what was typed ----------------------------------


@pytest.mark.parametrize("search", ["identifier", "name"])
def test_invalid_find_does_not_echo_its_input(client, keeper, search):
    client.force_login(keeper)
    term = "DEMO-REVIEW-INVALID" * 7
    if search == "identifier":
        data, form = {"search": "identifier", "find-text": term}, "find_form"
    else:
        data, form = {"search": "name", "name-family_name": term}, "name_form"
    response = client.post(reverse("patients:find"), data)
    assert response.status_code == 200 and response.context[form].errors
    assert term.encode() not in response.content
    assert b"at most" in response.content  # the error is still shown


def test_a_one_letter_name_search_says_why_without_echoing(client, keeper):
    client.force_login(keeper)
    response = client.post(reverse("patients:find"), {"search": "name", "name-family_name": "Q"})
    assert response.context["name_form"].errors
    assert 'value="Q"' not in response.content.decode()
