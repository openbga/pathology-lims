"""Review round 1 of Patients and their identifiers (.local review report R07, R08, R09, R10, R13,
R16, R17, R21, R23): registration, correction and the database rules. The reviewer's proving tests,
kept as regression tests, with the cases next to each."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.apps import apps
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse

from clients.models import Clinician, ClinicianIdentifier
from core.models import AccessKind, AccessRecord, AuditEvent
from core.patient_information import PATIENT_VALUE, fields_of
from patients import services
from patients.ages import lab_today, years_before
from patients.models import Patient, PatientCorrection, PatientNumberCounter
from patients.services import (
    DuplicateIdentifier,
    add_identifier,
    correct_identifier,
    create_patient,
    read_confirmation,
    set_identifier_status,
    update_patient,
)

from .support import (
    ADDRESS,
    CITY,
    FAMILY,
    GIVEN,
    MARKED,
    OTHER,
    PHONE,
    record_patient,
    row_of,
)

pytestmark = pytest.mark.django_db


# --- R07: a correction keeps what it replaced, marked -------------------------------------------


def test_earlier_name_survives_only_in_a_marked_field(keeper, female):
    earlier = "Demo-Previous"
    patient = create_patient(actor=keeper, sex=female, family_name=earlier)
    updated = update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name="Demo-Corrected",
        reason="Spelling corrected",
    )
    assert row_of(updated).family_name == "Demo-Corrected"
    event = AuditEvent.objects.get(action="patient.updated")
    assert earlier not in str([event.before, event.after, event.reason])
    marked_text = [
        (model, field)
        for model in apps.get_models()
        for field in fields_of(model)
        if model._meta.get_field(field).get_internal_type() in {"TextField", "CharField"}
    ]
    assert any(model.objects.filter(**{field: earlier}).exists() for model, field in marked_text)


def test_each_correction_keeps_the_details_as_they_stood(keeper, female, male):
    patient = record_patient(keeper, female)
    update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Spelling",
        family_name="Zzsecond",
        sex=male.pk,
    )
    update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=2,
        reason="Moved",
        city="Zzthirdcity",
    )
    first, second = PatientCorrection.objects.order_by("revision")
    assert (first.revision, first.changed) == (2, ["family_name", "sex"])
    assert (first.family_name, first.sex_id, first.city) == (FAMILY, female.pk, MARKED["city"])
    assert (second.revision, second.changed) == (3, ["city"])
    assert (second.family_name, second.city) == ("Zzsecond", MARKED["city"])
    assert first.corrected_by == keeper
    # The correction's own audit trail is the patient's event: nothing marked in it.
    assert not AuditEvent.objects.filter(object_type="patients.patientcorrection").exists()
    event = AuditEvent.objects.filter(action="patient.updated").latest("occurred_at")
    assert event.before["city"] == PATIENT_VALUE and event.after["revision"] == 3


def test_a_refused_correction_keeps_nothing(keeper, female):
    patient = record_patient(keeper, female)
    with pytest.raises(ValidationError):
        update_patient(
            actor=keeper, patient_id=patient.pk, expected_revision=1, reason="Same", **MARKED
        )
    with pytest.raises(ValidationError):
        update_patient(
            actor=keeper, patient_id=patient.pk, expected_revision=7, reason="Old", city="Zz"
        )
    assert not PatientCorrection.objects.exists()


def test_a_correction_record_is_never_changed_or_deleted(keeper, female):
    patient = record_patient(keeper, female)
    update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, reason="Spelling", phone=""
    )
    correction = PatientCorrection.objects.get()
    for statement in (
        "UPDATE patients_patientcorrection SET family_name = 'Zzaltered'",
        "DELETE FROM patients_patientcorrection",
    ):
        with pytest.raises(IntegrityError, match="kept as they were recorded"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(statement)
    correction.refresh_from_db()
    assert correction.family_name == FAMILY


def history_reveal(client, patient):
    """The detail page and the (correction, detail) of every Reveal its history offers."""
    page = client.get(reverse("patients:detail", args=[patient.pk]))
    return page, [
        (reveal["correction"], reveal["detail"])
        for entry in page.context["history"]
        for reveal in entry["reveals"]
    ]


def test_a_holder_reveals_what_a_correction_replaced(client, keeper, female, billing):
    patient = record_patient(keeper, female)
    update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Spelling",
        family_name="Zzcorrected",
    )
    client.force_login(keeper)
    page, corrections = history_reveal(client, patient)
    correction = PatientCorrection.objects.get().pk
    # The family name was corrected: the one detail it replaced, the name, is offered.
    assert corrections == [(correction, "name")]
    assert FAMILY not in page.content.decode()
    url = reverse("patients:correction-reveal", args=[correction, "name"])
    assert url in page.content.decode()
    shown = client.post(url, headers={"HX-Request": "true"})
    body = shown.content.decode()
    assert shown.status_code == 200
    assert FAMILY in body and GIVEN in body
    assert OTHER not in body and ADDRESS not in body and PHONE not in body
    assert "Zzcorrected" not in shown.content.decode() and "no-store" in shown["Cache-Control"]
    record = AccessRecord.objects.get(account=keeper, kind=AccessKind.REVEALED)
    assert (record.object_type, record.object_id) == (
        "patients.patientcorrection",
        str(correction),
    )
    # Without JavaScript the same detail comes as a small page that names what it shows.
    plain = client.post(url)
    assert "Name before this correction" in plain.content.decode()
    # A reader without the permission is offered nothing and refused, and nothing is recorded.
    client.force_login(billing)
    page, offered = history_reveal(client, patient)
    assert offered == [] and url not in page.content.decode()
    assert client.post(url).status_code == 403
    assert not AccessRecord.objects.filter(account=billing, kind=AccessKind.REVEALED).exists()
    assert client.get(url).status_code == 405


def test_a_correction_reveals_each_detail_it_replaced_on_its_own(client, keeper, female):
    patient = record_patient(keeper, female)
    update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Moved",
        city="Zznewcity",
        phone="555-0199",
    )
    correction = PatientCorrection.objects.get().pk
    client.force_login(keeper)
    page, offered = history_reveal(client, patient)
    assert offered == [(correction, "address"), (correction, "phone")]
    assert CITY not in page.content.decode() and PHONE not in page.content.decode()
    shown = {}
    for detail in ("address", "phone"):
        url = reverse("patients:correction-reveal", args=[correction, detail])
        response = client.post(url, headers={"HX-Request": "true"})
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        shown[detail] = response.content.decode()
    # Each shows its own detail as it stood, and none of the others.
    assert (
        ADDRESS in shown["address"] and CITY in shown["address"] and PHONE not in shown["address"]
    )
    assert PHONE in shown["phone"] and CITY not in shown["phone"] and FAMILY not in shown["phone"]
    assert "Zznewcity" not in shown["address"] + shown["phone"]
    assert AccessRecord.objects.filter(account=keeper, kind=AccessKind.REVEALED).count() == 2
    # A detail the correction did not change, or that is not one, is not found.
    for detail in ("name", "other-names", "birth-date", "no-such-detail"):
        url = reverse("patients:correction-reveal", args=[correction, detail])
        assert client.post(url).status_code == 404, detail
    assert AccessRecord.objects.filter(account=keeper, kind=AccessKind.REVEALED).count() == 2


# --- R08, R09: the database keeps the identifier rules -------------------------------------------


def test_clinician_identifier_requires_a_clinician_scheme_in_the_database(mrn, clinician_scheme):
    clinician = Clinician.objects.create(family_name="Demo-Ordering")
    with pytest.raises(IntegrityError, match="clinician identifier scheme"):
        with transaction.atomic():
            ClinicianIdentifier.objects.create(
                clinician=clinician, scheme=mrn, value="DEMO-DIRECTORY"
            )
    # Under a clinician scheme it is recorded as before.
    assert ClinicianIdentifier.objects.create(
        clinician=clinician, scheme=clinician_scheme, value="DEMO-DIRECTORY"
    ).pk


def test_matching_key_of_a_saved_identifier_is_immutable(keeper, female, mrn):
    patient = create_patient(
        actor=keeper, sex=female, identifiers=[(mrn, "Example issuer", "DEMO-FIXED")]
    )
    identifiers = row_of(patient).identifiers
    original = identifiers.get()
    with pytest.raises(IntegrityError, match="matching key"):
        with transaction.atomic():
            identifiers.filter(pk=original.pk).update(value_key="differentfixturekey")
    with pytest.raises(IntegrityError, match="matching keys"):
        with transaction.atomic():
            identifiers.filter(pk=original.pk).update(issuer_key="differentfixturekey")
    # Its status still changes.
    identifiers.filter(pk=original.pk).update(is_active=False)


# --- R10: an identifier's issuer is part of what it is ----------------------------------------


def test_sole_identifier_can_be_corrected_without_inventing_a_name_or_second_identifier(
    keeper, female, mrn
):
    value = "DEMO-CORRECTION"
    patient = create_patient(actor=keeper, sex=female, identifiers=[(mrn, "Example A", value)])
    identifiers = row_of(patient).identifiers
    current = identifiers.get()
    # Retiring the only identifier of a nameless patient is still refused.
    with pytest.raises(ValidationError, match="the one that names them"):
        set_identifier_status(
            actor=keeper,
            identifier_id=current.pk,
            expected_revision=1,
            is_active=False,
            reason="Wrong issuer",
        )
    # It is corrected in one change: the old row is retired and the replacement added with it.
    corrected = correct_identifier(
        actor=keeper,
        identifier_id=current.pk,
        expected_revision=1,
        value=value,
        issuer="Example B",
        reason="Correcting the issuing facility",
    )
    assert corrected.patient == patient.pk and corrected.is_active
    assert identifiers.filter(is_active=True).get().pk == corrected.pk
    assert identifiers.filter(is_active=True).get().issuer == "Example B"
    assert identifiers.filter(is_active=False).get().pk == current.pk
    assert identifiers.count() == 2
    assert row_of(patient).family_name == ""
    # Adding the right one first and retiring the wrong one afterwards still works: they differ by
    # issuer.
    second = "DEMO-SECOND"
    other = create_patient(actor=keeper, sex=female, identifiers=[(mrn, "Example A", second)])
    kept = row_of(other).identifiers.get()
    add_identifier(actor=keeper, patient_id=other.pk, scheme=mrn, issuer="Example B", value=second)
    set_identifier_status(
        actor=keeper,
        identifier_id=kept.pk,
        expected_revision=1,
        is_active=False,
        reason="Correcting the issuing facility",
    )
    assert row_of(other).identifiers.filter(is_active=True).get().issuer == "Example B"
    assert row_of(other).identifiers.filter(is_active=False).get().pk == kept.pk
    # The same issuer again, however capitalised, is the same identifier.
    with pytest.raises(ValidationError, match="from this issuer"):
        add_identifier(
            actor=keeper, patient_id=other.pk, scheme=mrn, issuer="example b", value=second
        )
    # Reactivating the original next to the right one is allowed: they differ by issuer.
    restored = set_identifier_status(
        actor=keeper,
        identifier_id=kept.pk,
        expected_revision=2,
        is_active=True,
        reason="Both are written on the requisition",
    )
    assert restored.is_active


# --- R13: an age and Estimated together ----------------------------------------------------------


@pytest.mark.parametrize("editing", [False, True])
@pytest.mark.parametrize("estimated", ["on", ""])
def test_age_saves_the_derived_date_with_or_without_the_box(
    client, keeper, female, editing, estimated
):
    client.force_login(keeper)
    data = {
        "sex": female.pk,
        "family_name": "Demo-Years",
        "age_years": "35",
        "birth_date": "",
        "birth_date_estimated": estimated,
    }
    url = reverse("patients:create")
    if editing:
        patient = create_patient(
            actor=keeper,
            sex=female,
            family_name=data["family_name"],
            birth_date=years_before(lab_today(), 34),
            birth_date_estimated=True,
        )
        url = reverse("patients:edit", args=[patient.pk])
        data.update(expected_revision=patient.revision, reason="Age corrected")
    response = client.post(url, data)
    assert response.status_code == 302, response.context["form"].errors.as_text()
    saved = Patient.objects.get()
    assert saved.birth_date == years_before(lab_today(), 35) and saved.birth_date_estimated


def test_a_date_and_an_age_together_are_refused(client, keeper, female):
    client.force_login(keeper)
    response = client.post(
        reverse("patients:create"),
        {
            "sex": female.pk,
            "family_name": "Demo-Both",
            "age_years": "35",
            "birth_date": "1990-01-01",
        },
    )
    assert response.status_code == 200
    assert "not both" in response.context["form"].errors.as_text()
    assert not Patient.objects.exists()


def test_estimated_without_a_date_or_an_age_is_refused(client, keeper, female):
    client.force_login(keeper)
    response = client.post(
        reverse("patients:create"),
        {"sex": female.pk, "family_name": "Demo-None", "birth_date_estimated": "on"},
    )
    assert response.status_code == 200 and not Patient.objects.exists()


# --- R16: a duplicate confirmation has a lifetime and binds revisions --------------------------


def notice(keeper, female, mrn, value="DEMO-TIME-CHECK"):
    data = [(mrn, "Example facility", value)]
    holder = record_patient(keeper, female, data)
    with pytest.raises(DuplicateIdentifier) as raised:
        record_patient(keeper, female, data, family_name="Zzsecond")
    return holder, data, raised.value


def test_duplicate_confirmation_expires(keeper, female, mrn):
    holder, data, exc = notice(keeper, female, mrn)
    now = signing.time.time()
    with patch.object(signing.time, "time", return_value=now + services.CONFIRMATION_MAX_AGE - 5):
        assert read_confirmation(exc.confirmation) is not None
    with patch.object(signing.time, "time", return_value=now + services.CONFIRMATION_MAX_AGE + 5):
        assert read_confirmation(exc.confirmation) is None
        with pytest.raises(DuplicateIdentifier):
            create_patient(
                actor=keeper,
                sex=female,
                family_name="Zzsecond",
                identifiers=data,
                confirm_duplicates=True,
                confirmation=exc.confirmation,
            )
    assert Patient.objects.count() == 1


def test_a_holder_changed_after_the_notice_is_shown_again(keeper, female, mrn):
    holder, data, exc = notice(keeper, female, mrn)
    update_patient(
        actor=keeper, patient_id=holder.pk, expected_revision=1, reason="Spelling", phone=""
    )
    with pytest.raises(DuplicateIdentifier) as again:
        create_patient(
            actor=keeper,
            sex=female,
            family_name="Zzsecond",
            identifiers=data,
            confirm_duplicates=True,
            confirmation=exc.confirmation,
        )
    created = create_patient(
        actor=keeper,
        sex=female,
        family_name="Zzsecond",
        identifiers=data,
        confirm_duplicates=True,
        confirmation=again.value.confirmation,
    )
    assert created.pk and Patient.objects.count() == 2


def test_the_receiving_patient_changed_after_the_notice_is_shown_again(keeper, female, mrn):
    record_patient(keeper, female, [(mrn, "", "DEMO-RECEIVE")])
    receiver = record_patient(keeper, female, family_name="Zzreceiver")
    with pytest.raises(DuplicateIdentifier) as exc:
        add_identifier(actor=keeper, patient_id=receiver.pk, scheme=mrn, value="DEMO-RECEIVE")
    update_patient(
        actor=keeper, patient_id=receiver.pk, expected_revision=1, reason="Moved", city="Zzx"
    )
    with pytest.raises(DuplicateIdentifier):
        add_identifier(
            actor=keeper,
            patient_id=receiver.pk,
            scheme=mrn,
            value="DEMO-RECEIVE",
            confirm_duplicates=True,
            confirmation=exc.value.confirmation,
        )
    assert receiver.identifiers.count() == 0


# --- R17: a refused form on a page drawn before another save says so ---------------------------


@pytest.mark.parametrize("form", ["edit", "status", "identifier-status"])
def test_invalid_stale_form_identifies_the_revision_conflict(client, keeper, female, mrn, form):
    patient = record_patient(keeper, female, [(mrn, "Example facility", "DEMO-STALE")])
    identifier = patient.identifiers.get()
    client.force_login(keeper)
    target = identifier if form == "identifier-status" else patient
    url = reverse(f"patients:{form}", args=[target.pk])
    shown = client.get(url).context["form"].initial["expected_revision"]
    if form == "identifier-status":
        set_identifier_status(
            actor=keeper,
            identifier_id=target.pk,
            expected_revision=shown,
            is_active=False,
            reason="Retired example identifier",
        )
    else:
        update_patient(
            actor=keeper,
            patient_id=target.pk,
            expected_revision=shown,
            phone="555-0120",
            reason="Updated callback number",
        )
    prior_events = AuditEvent.objects.count()
    response = client.post(url, {"expected_revision": shown, "sex": female.pk, "reason": ""})
    assert response.status_code == 200
    assert "reason" in response.context["form"].errors
    assert AuditEvent.objects.count() == prior_events
    assert "reload" in response.context["form"].errors.as_text().lower()


@pytest.mark.parametrize("form", ["edit", "status", "identifier-status"])
def test_an_invalid_current_form_does_not_claim_a_conflict(client, keeper, female, mrn, form):
    patient = record_patient(keeper, female, [(mrn, "Example facility", "DEMO-FRESH")])
    target = patient.identifiers.get() if form == "identifier-status" else patient
    client.force_login(keeper)
    url = reverse(f"patients:{form}", args=[target.pk])
    response = client.post(url, {"expected_revision": 1, "sex": female.pk, "reason": ""})
    assert "reason" in response.context["form"].errors
    assert "reload" not in response.context["form"].errors.as_text().lower()


# --- R21: the number sorts by its sequence -------------------------------------------------------


def test_patient_number_order_across_seven_digits(client, keeper, female):
    PatientNumberCounter.objects.create(key="", last=999998)
    first = create_patient(actor=keeper, sex=female, family_name="Demo-First")
    second = create_patient(actor=keeper, sex=female, family_name="Demo-Second")
    assert [first.number, second.number] == ["PT-999999", "PT-1000000"]
    client.force_login(keeper)
    ascending = client.get(reverse("patients:list"), {"sort": "number"})
    assert [row.number for row in ascending.context["page_obj"]] == [first.number, second.number]
    descending = client.get(reverse("patients:list"), {"sort": "-number"})
    assert [row.number for row in descending.context["page_obj"]] == [second.number, first.number]


# --- R23: the date limits apply to a date being recorded or changed ------------------------------


def test_unrelated_correction_after_oldest_accepted_birthday(keeper, female, monkeypatch):
    first = date(2025, 1, 10)
    monkeypatch.setattr(services, "lab_today", lambda: first)
    patient = create_patient(
        actor=keeper, sex=female, family_name="Demo-Historical", birth_date=years_before(first, 150)
    )
    monkeypatch.setattr(services, "lab_today", lambda: first + timedelta(days=1))
    updated = update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        phone="555-0133",
        reason="Updated callback number",
    )
    assert row_of(updated).phone == "555-0133"
    assert row_of(updated).birth_date == row_of(patient).birth_date
    # Changing the date still checks it: one more day back is refused, a later one is taken.
    with pytest.raises(ValidationError, match="more than 150 years"):
        update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=updated.revision,
            birth_date=years_before(first, 150) - timedelta(days=1),
            reason="Typed again",
        )
    with pytest.raises(ValidationError, match="after today"):
        update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=updated.revision,
            birth_date=first + timedelta(days=2),
            reason="Typed again",
        )
    later = update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=updated.revision,
        birth_date=date(1950, 5, 5),
        reason="Date corrected",
    )
    assert row_of(later).birth_date == date(1950, 5, 5)


def test_recording_a_patient_still_checks_the_date(keeper, female):
    today = lab_today()
    with pytest.raises(ValidationError, match="after today"):
        create_patient(
            actor=keeper, sex=female, family_name="Demo", birth_date=today + timedelta(days=1)
        )
    with pytest.raises(ValidationError, match="more than 150 years"):
        create_patient(
            actor=keeper,
            sex=female,
            family_name="Demo",
            birth_date=years_before(today, 150) - timedelta(days=1),
        )


def test_correcting_needs_the_permission_still(keeper_without_grant, keeper, female):
    patient = record_patient(keeper, female)
    with pytest.raises(PermissionDenied):
        update_patient(
            actor=keeper_without_grant,
            patient_id=patient.pk,
            expected_revision=1,
            reason="X",
            phone="",
        )
    assert not PatientCorrection.objects.exists()
