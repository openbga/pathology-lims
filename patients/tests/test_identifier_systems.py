"""The external system a patient's identifier comes from: recorded, matched, corrected and merged
with the identifier, offered on the forms and shown on the patient's pages. Synthetic data only."""

import threading
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from external_systems.models import ExternalSystem
from external_systems.services import update_system
from patients import merging, services
from patients.models import Patient, PatientIdentifier
from patients.selectors import find_patients, possible_duplicates

from .support import IDENTIFIER, events, record_patient
from .test_database import Worker, holding, waiting
from .test_views import logged_in, text

ISSUER = "Example Hospital"
MIGRATION = "patients.migrations.0004_identifier_external_system"


@pytest.fixture
def records(db):
    return ExternalSystem.objects.create(
        name="Example hospital records", address="https://records.example.org/"
    )


@pytest.fixture
def orders(db):
    return ExternalSystem.objects.create(
        name="Example hospital orders", address="https://orders.example.org/"
    )


def retire(system):
    ExternalSystem.objects.filter(pk=system.pk).update(is_active=False)


def refused(call, field, message):
    with pytest.raises(ValidationError) as raised:
        call()
    assert raised.value.message_dict == {field: [message]}


def add(actor, patient, scheme, system=None, value=IDENTIFIER, issuer=ISSUER, **confirm):
    facts = services.add_identifier(
        actor=actor,
        patient_id=patient.pk,
        scheme=scheme,
        system=system,
        issuer=issuer,
        value=value,
        **confirm,
    )
    return PatientIdentifier.objects.get(pk=facts.pk)


def correct(actor, identifier, **changes):
    facts = services.correct_identifier(
        actor=actor,
        identifier_id=identifier.pk,
        expected_revision=identifier.revision,
        **{
            "value": identifier.value,
            "issuer": identifier.issuer,
            "reason": "Read again from the requisition",
            **changes,
        },
    )
    return PatientIdentifier.objects.get(pk=facts.pk)


# --- Recording and matching ---------------------------------------------------------------------


def test_a_system_is_kept_with_the_identifier_and_named_in_its_history(
    keeper, female, mrn, records
):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    identifier = patient.identifiers.get()
    assert identifier.system == records
    [event] = events("patient_identifier.added")
    after = event.after
    assert (after["system"], after["system_name"]) == (records.pk, records.name)
    assert IDENTIFIER not in str(after)
    # One with no system says so and names none.
    plain = record_patient(keeper, female, [(mrn, ISSUER, "DEMO-2")], family_name="Zzplain")
    assert plain.identifiers.get().system is None
    event = AuditEvent.objects.get(
        object_type="patients.patientidentifier", object_id=str(plain.identifiers.get().pk)
    )
    assert event.after["system"] is None and "system_name" not in event.after


def test_the_system_is_part_of_what_an_identifier_is_on_its_patient(
    keeper, female, mrn, records, orders
):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    refused(lambda: add(keeper, patient, mrn, records), "value", services.ALREADY_HELD)
    add(keeper, patient, mrn, orders)
    assert patient.identifiers.filter(is_active=True).count() == 2
    for first, second in ((records, records.pk), (records, None), (None, records), (None, None)):
        rows = [(mrn, ISSUER, "A1", first), (mrn, ISSUER, "a-1", second)]
        refused(lambda rows=rows: record_patient(keeper, female, rows), "value", services.TWICE)
    rows = [(mrn, ISSUER, "A1", records), (mrn, ISSUER, "A1", orders)]
    assert record_patient(keeper, female, rows, family_name="Zztwo").identifiers.count() == 2


@pytest.mark.parametrize("named_first", [True, False])
def test_a_number_is_not_repeated_on_a_patient_to_name_or_leave_out_its_system(
    keeper, female, mrn, records, orders, named_first
):
    first, second = (records, None) if named_first else (None, records)
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, first)])
    old = patient.identifiers.get()
    refused(lambda: add(keeper, patient, mrn, second), "value", services.HELD_WITHOUT_SYSTEM)
    if first is None:
        refused(lambda: add(keeper, patient, mrn), "value", services.ALREADY_HELD)
    # Another issuer's is another identifier.
    add(keeper, patient, mrn, second, issuer="Example Clinic")
    # Correct is the way to name or clear it, and the one it replaced cannot come back beside it.
    correct(keeper, old, system=second)
    again = {"actor": keeper, "identifier_id": old.pk, "reason": "Checked", "is_active": True}
    refused(
        lambda: services.set_identifier_status(**again, expected_revision=2),
        "value",
        services.HELD_WITHOUT_SYSTEM,
    )
    page = logged_in(keeper).get(reverse("patients:identifier-status", args=[old.pk]))
    assert page.context["unavailable"] == services.HELD_WITHOUT_SYSTEM


@pytest.mark.parametrize("named", [True, False])
def test_the_database_keeps_one_active_identifier_of_a_system_or_of_none(
    keeper, female, mrn, records, named
):
    patient = record_patient(keeper, female)
    row = {"patient": patient, "scheme": mrn, "value": "D-1", "system": records if named else None}
    PatientIdentifier.objects.create(**row)
    with pytest.raises(IntegrityError, match="patient_identifier_active"), transaction.atomic():
        PatientIdentifier.objects.create(**row)
    PatientIdentifier.objects.create(**row, is_active=False)


def test_search_and_duplicate_checks_find_a_number_whatever_system_it_names(
    keeper, female, mrn, records
):
    named = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    other = record_patient(keeper, female, family_name="Zzother")
    with pytest.raises(services.DuplicateIdentifier) as raised:
        add(keeper, other, mrn)
    add(keeper, other, mrn, confirm_duplicates=True, confirmation=raised.value.confirmation)
    found = {row.pk for row in find_patients(keeper, IDENTIFIER, mrn).by_identifier}
    assert found == {named.pk, other.pk}
    [group] = possible_duplicates(keeper, basis="identifier").object_list
    assert [row.pk for row in group.patients] == [named.pk, other.pk]


@pytest.mark.parametrize("system", ["retired", "missing", "text", True, 0])
def test_only_an_active_system_from_the_list_is_taken(keeper, female, mrn, records, system):
    patient = record_patient(keeper, female)
    if system == "retired":
        retire(records)
        system = records
    elif system == "missing":
        system = 10**9
    before = AuditEvent.objects.count()
    for call in (
        lambda: add(keeper, patient, mrn, system),
        lambda: record_patient(keeper, female, [(mrn, ISSUER, "D-9", system)]),
    ):
        with pytest.raises(ValidationError) as raised:
            call()
        assert set(raised.value.message_dict) == {"system"}
    assert AuditEvent.objects.count() == before and not PatientIdentifier.objects.exists()


# --- Correcting ---------------------------------------------------------------------------------


def test_a_correction_keeps_changes_or_clears_the_system(keeper, female, mrn, records, orders):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER)])
    first = patient.identifiers.get()
    named = correct(keeper, first, system=records)
    assert named.system == records and named.value == IDENTIFIER
    first.refresh_from_db()
    assert first.system is None and not first.is_active
    # Left out, the system stays; the same details are no change.
    rewritten = correct(keeper, named, value=IDENTIFIER.lower())
    assert rewritten.system == records
    with pytest.raises(ValidationError, match="Change at least one detail"):
        correct(keeper, rewritten)
    moved = correct(keeper, rewritten, system=orders.pk)
    cleared = correct(keeper, moved, system=None)
    assert moved.system == orders and cleared.system is None
    assert list(patient.identifiers.filter(is_active=True)) == [cleared]
    # Another active identifier of the patient is not written twice.
    named = correct(keeper, cleared, system=orders)
    add(keeper, patient, mrn, records)
    refused(lambda: correct(keeper, named, system=records), "value", services.ALREADY_HELD)
    refused(lambda: correct(keeper, named, system=None), "value", services.HELD_WITHOUT_SYSTEM)


def test_a_retired_system_stays_on_its_identifiers_and_takes_no_new_one(
    keeper, female, mrn, records, orders
):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    retire(records)
    retire(orders)
    identifier = correct(keeper, patient.identifiers.get(), value="DEMO-3")
    assert identifier.system == records
    refused(
        lambda: correct(keeper, identifier, system=orders), "system", services.SYSTEM_NOT_OFFERED
    )
    off = {"actor": keeper, "identifier_id": identifier.pk, "reason": "Checked"}
    services.set_identifier_status(**off, expected_revision=1, is_active=False)
    services.set_identifier_status(**off, expected_revision=2, is_active=True)
    identifier.refresh_from_db()
    assert identifier.is_active and identifier.system == records
    cleared = correct(keeper, identifier, system=None)
    refused(lambda: correct(keeper, cleared, system=records), "system", services.SYSTEM_NOT_OFFERED)


# --- Merging ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kept_names", "merged_names", "left"),
    [
        ("records", "records", 1),
        (None, None, 1),
        (None, "records", 0),
        ("records", None, 0),
        ("records", "orders", 0),
    ],
)
def test_a_merge_retires_only_the_copy_from_the_same_system(
    supervisor, female, mrn, records, orders, kept_names, merged_names, left
):
    systems = {"records": records, "orders": orders, None: None}
    kept = record_patient(supervisor, female)
    merged = record_patient(supervisor, female, family_name="Zzcopy")
    PatientIdentifier.objects.create(
        patient=kept, scheme=mrn, value="M-1", system=systems[kept_names]
    )
    moving = PatientIdentifier.objects.create(
        patient=merged, scheme=mrn, value="m 1", system=systems[merged_names]
    )
    result = merging.merge_patients(
        actor=supervisor,
        kept_id=kept.pk,
        merged_id=merged.pk,
        reason="Registered twice",
        evidence=merging.merge_evidence(supervisor, kept.pk, merged.pk),
    )
    assert (result.identifiers_left, result.identifiers_moved) == (left, 1 - left)
    moving.refresh_from_db()
    assert moving.system == systems[merged_names]
    assert (moving.patient_id, moving.is_active) == (
        (merged.pk, False) if left else (kept.pk, True)
    )


# --- The database -------------------------------------------------------------------------------


def test_the_database_refuses_changing_the_system_of_an_identifier(
    keeper, female, mrn, records, orders
):
    named = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    plain = record_patient(keeper, female, [(mrn, ISSUER, "D-2")], family_name="Zzplain")
    for patient, system in ((named, orders), (named, None), (plain, records)):
        with pytest.raises(DatabaseError, match="keeps the external system"), transaction.atomic():
            patient.identifiers.update(system=system)


def test_unapplying_is_refused_once_an_identifier_names_a_system(keeper, female, mrn, records):
    # What unapplying runs first: the reverse of the last operation.
    module = import_module(MIGRATION)
    guard = module.Migration.operations[-1].reverse_sql
    assert guard == module.GUARD and "NOT IN ('read committed'" in guard
    record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER)])
    with connection.cursor() as cursor:
        cursor.execute(guard)
        record_patient(keeper, female, [(mrn, ISSUER, "D-2", records)], family_name="Zzother")
        with pytest.raises(DatabaseError, match="stays applied"), transaction.atomic():
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_retiring_a_system_waits_for_an_identifier_being_added(make_user, female, mrn, records):
    keeper = make_user("sys-keeper", "client_services", grant=True)
    administrator = make_user("sys-admin", "admin")
    patient = record_patient(keeper, female)
    started, release = threading.Event(), threading.Event()
    adding = Worker(holding(lambda: add(keeper, patient, mrn, records), started, release)).start()
    assert started.wait(timeout=20)
    retiring = Worker(
        lambda: update_system(
            actor=administrator,
            system_id=records.pk,
            expected_revision=1,
            name=records.name,
            address=records.address,
            is_active=False,
            reason="Closed",
        )
    ).start()
    try:
        assert waiting(retiring)
    finally:
        release.set()
    assert adding.join().system_id == records.pk
    assert retiring.join().is_active is False
    refused(
        lambda: add(keeper, patient, mrn, records, value="D-3"),
        "system",
        services.SYSTEM_NOT_OFFERED,
    )


# --- The pages ----------------------------------------------------------------------------------


def test_a_laboratory_without_external_systems_does_not_see_the_field(keeper, female, mrn, records):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER)])
    client = logged_in(keeper)
    add_page = reverse("patients:identifier-add", args=[patient.pk])
    pages = (
        reverse("patients:create"),
        add_page,
        reverse("patients:identifier-correct", args=[patient.identifiers.get().pk]),
    )
    for page in pages:
        assert "External system" in text(client.get(page))
    retire(records)
    for page in pages:
        assert "External system" not in text(client.get(page))
    # One retired while the form was open is refused, never dropped.
    answer = client.post(add_page, {"scheme": mrn.pk, "value": "D-7", "system": records.pk})
    assert answer.context["form"].errors["system"] == ["Choose an active external system."]
    assert patient.identifiers.count() == 1


def test_a_keeper_records_a_patient_and_an_identifier_with_their_system(
    keeper, female, mrn, records, orders
):
    client = logged_in(keeper)
    details = {"family_name": "Zzform", "sex": female.pk, "identifier_system": records.pk}
    answer = client.post(reverse("patients:create"), details)
    assert "identifier_scheme" in answer.context["form"].errors
    details.update(identifier_scheme=mrn.pk, identifier_value="D-1")
    assert client.post(reverse("patients:create"), details).status_code == 302
    patient = Patient.objects.get()
    assert patient.identifiers.get().system == records
    address = reverse("patients:identifier-add", args=[patient.pk])
    client.post(address, {"scheme": mrn.pk, "value": "D-2", "system": orders.pk})
    assert patient.identifiers.get(value="D-2").system == orders


def test_the_patient_pages_name_the_system_only_to_staff_who_see_identifiers(
    keeper, keeper_without_grant, female, mrn, records
):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER)])
    page = reverse("patients:detail", args=[patient.pk])
    assert "External system" not in text(logged_in(keeper).get(page))
    identifier = add(keeper, patient, mrn, records, value="DEMO-000731")
    retire(records)
    shown = text(logged_in(keeper).get(page))
    assert records.name in shown and "(retired)" in shown and IDENTIFIER not in shown
    assert records.name not in text(logged_in(keeper_without_grant).get(page))
    for name in ("identifier-status", "identifier-correct"):
        shown = text(logged_in(keeper).get(reverse(f"patients:{name}", args=[identifier.pk])))
        assert records.name in shown and "(retired)" in shown and IDENTIFIER not in shown


def test_the_correction_form_starts_at_the_system_and_corrects_it(
    keeper, female, mrn, records, orders
):
    patient = record_patient(keeper, female, [(mrn, ISSUER, IDENTIFIER, records)])
    old = patient.identifiers.get()
    retire(records)
    client = logged_in(keeper)
    page = reverse("patients:identifier-correct", args=[old.pk])
    form = client.get(page).context["form"]
    assert form["system"].value() == records.pk
    assert set(form.fields["system"].queryset) == {records, orders}
    posted = {"value": "DEMO-4", "issuer": ISSUER, "reason": "Misread", "expected_revision": 1}
    assert client.post(page, {**posted, "system": orders.pk}).status_code == 302
    assert patient.identifiers.get(is_active=True).system == orders
