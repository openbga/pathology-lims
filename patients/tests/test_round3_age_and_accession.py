"""Rounds 3 and 4: the age every reader sees on every patients surface (the range, a holder of the
permission included; the clinical age only with the date of birth's reveal, round 4's V11), and
the holds the accession of a case takes (hold_identifier_holders, hold_case_patient). Synthetic
data only."""

import threading
from datetime import date, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.seeding import SeedContext
from patients import seed as patients_seed
from patients.ages import lab_today
from patients.models import Patient
from patients.selectors import (
    CasePatient,
    find_patients,
    offered_patient,
    offered_patients,
    patient_by_number,
)
from patients.services import (
    DuplicateIdentifier,
    create_patient,
    hold_case_patient,
    hold_identifier_holders,
    set_patient_status,
    update_patient,
)

from .conftest import PASSWORD
from .support import events, payload_text, record_patient
from .test_database import Worker, holding, waiting

RANGE = "Under 2 years"
CLINICAL = "6 days"
VALUE = "DEMO-R3-0001"


@pytest.fixture(autouse=True)
def sexes(female, male, unknown):
    return {"F": female, "M": male, "U": unknown}


@pytest.fixture
def infant(keeper, female, mrn):
    born = lab_today() - timedelta(days=6)
    return record_patient(keeper, female, [(mrn, "Example Hospital", VALUE)], birth_date=born)


def asserts_age(text, holder, shown=True):
    """The page's text: the range for every reader, a holder of the permission included, and never
    the clinical age, which only the date of birth's reveal shows (patients.ages; the help text of a
    page may say "days" of the age rule, so the age itself is what is looked for). `shown`: the
    page shows the age at all. `holder` is kept to name the reader in a failure."""
    assert CLINICAL not in text, holder
    if shown:
        assert RANGE in text, holder


READERS = [("billing", False), ("keeper_without_grant", False), ("keeper", True)]


@pytest.fixture(params=READERS, ids=[name for name, _ in READERS])
def reader(request):
    return request.getfixturevalue(request.param[0]), request.param[1]


@pytest.mark.django_db
def test_the_patient_page_shows_every_reader_the_range(client, infant, reader):
    user, holder = reader
    client.force_login(user)
    response = client.get(reverse("patients:detail", args=[infant.pk]))
    assert response.status_code == 200
    assert response.context["patient"].age == RANGE
    asserts_age(response.content.decode(), holder)


@pytest.mark.django_db
def test_the_patients_list_shows_every_reader_the_range(client, infant, reader):
    user, holder = reader
    client.force_login(user)
    response = client.get(reverse("patients:list"))
    assert [row.age for row in response.context["page_obj"]] == [RANGE]
    asserts_age(response.content.decode(), holder)


@pytest.mark.django_db
@pytest.mark.parametrize("typed", ["number", "identifier"])
def test_find_a_patient_shows_every_reader_the_range(client, infant, reader, typed):
    user, holder = reader
    client.force_login(user)
    text = infant.number if typed == "number" else VALUE
    response = client.post(reverse("patients:find"), {"search": "identifier", "find-text": text})
    assert [row["facts"].age for row in response.context["results"]] == [RANGE]
    asserts_age(response.content.decode(), holder)


@pytest.mark.django_db
def test_the_selectors_give_every_reader_the_range(infant, reader):
    user, holder = reader
    want = RANGE
    assert find_patients(user, infant.number).by_number[0].age == want
    assert find_patients(user, VALUE).by_identifier[0].age == want
    assert patient_by_number(user, infant.number).age == want
    assert [row.age for row in offered_patients(user)] == [want]
    assert offered_patient(user, infant.pk).age == want


@pytest.mark.django_db
@pytest.mark.parametrize("page", ["patients:status", "patients:identifier-add"])
@pytest.mark.parametrize("who", ["keeper_without_grant", "keeper"])
def test_the_status_and_add_identifier_pages_show_every_reader_the_range(
    client, infant, request, page, who
):
    client.force_login(request.getfixturevalue(who))
    response = client.get(reverse(page, args=[infant.pk]))
    assert response.status_code == 200
    assert response.context["patient"].age == RANGE
    asserts_age(response.content.decode(), who == "keeper", shown=page == "patients:status")


# --- A change is no reveal -----------------------------------------------------------------------


@pytest.mark.django_db
def test_a_duplicate_notice_carries_the_range_even_for_a_holder(keeper, infant, mrn, female):
    with pytest.raises(DuplicateIdentifier) as raised:
        create_patient(
            actor=keeper, sex=female, identifiers=[(mrn, "Example Hospital", VALUE)], reason="r"
        )
    shown = [row for rows in raised.value.holders.values() for row in rows]
    assert [row.pk for row in shown] == [infant.pk]
    assert [row.age for row in shown] == [RANGE]


@pytest.mark.django_db
def test_what_create_and_update_return_carries_the_range_for_a_holder(keeper, female):
    born = lab_today() - timedelta(days=6)
    made = create_patient(
        actor=keeper, sex=female, family_name="Zzborn", birth_date=born, reason="Recorded"
    )
    assert made.age == RANGE
    changed = update_patient(
        actor=keeper, patient_id=made.pk, expected_revision=made.revision, reason="r", city="Zzcity"
    )
    assert changed.age == RANGE


@pytest.mark.django_db
def test_no_audit_payload_holds_the_clinical_age_or_the_birth_date(keeper, female):
    born = lab_today() - timedelta(days=6)
    made = create_patient(
        actor=keeper, sex=female, family_name="Zzborn", birth_date=born, reason="Recorded"
    )
    update_patient(
        actor=keeper,
        patient_id=made.pk,
        expected_revision=made.revision,
        reason="r",
        birth_date=born - timedelta(days=1),
    )
    text = payload_text(*events(object_type="patients.patient"))
    assert text.strip() and "patient.created" in {e.action for e in events()}
    for leaked in (CLINICAL, "7 days", born.isoformat(), (born - timedelta(days=1)).isoformat()):
        assert leaked not in text


# --- hold_case_patient ---------------------------------------------------------------------------


def held(actor, patient, collected_on, **extra):
    with transaction.atomic():
        return hold_case_patient(
            actor=actor, patient_id=patient.pk, collected_on=collected_on, **extra
        )


@pytest.fixture
def adult(keeper, female):
    return record_patient(keeper, female, birth_date=date(1970, 3, 15))


@pytest.mark.django_db
def test_hold_case_patient_returns_the_collection_year_bound(keeper, adult):
    # Receipt validation must never receive the full birth date from the database.
    columns = []

    def projected(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if 'FROM "patients_patient"' in sql:
            columns.extend(col.name for col in context["cursor"].description)
        return result

    with connection.execute_wrapper(projected):
        got = held(keeper, adult, date(2025, 3, 14))
    assert "birth_year_start" in columns and "birth_date" not in columns
    assert isinstance(got, CasePatient)
    assert list(vars(got)) == (
        "pk number revision sex_id sex age_range_upper_years age_estimated is_demonstration".split()
    )
    assert (got.pk, got.number, got.revision) == (adult.pk, adult.number, adult.revision)
    assert (got.sex_id, got.sex) == (adult.sex_id, "Female")
    assert (got.age_range_upper_years, got.age_estimated) == (55, False)


@pytest.mark.django_db
def test_hold_case_patient_without_a_birth_date_has_no_age_and_no_bound(keeper, female):
    got = held(keeper, record_patient(keeper, female, birth_date=None), date(2025, 3, 14))
    assert (got.age_range_upper_years, got.age_estimated) == (None, False)


@pytest.mark.django_db
def test_hold_case_patient_marks_an_estimated_birth_date(keeper, female):
    patient = record_patient(
        keeper, female, birth_date=date(1970, 3, 15), birth_date_estimated=True
    )
    got = held(keeper, patient, date(2025, 3, 14))
    assert (got.age_range_upper_years, got.age_estimated) == (55, True)


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["keeper_without_grant", "supervisor"])
def test_hold_case_patient_needs_no_capability(adult, request, who):
    assert held(request.getfixturevalue(who), adult, date(2025, 3, 14)).pk == adult.pk


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["billing", "histotechnologist"])
def test_hold_case_patient_is_refused_to_roles_that_do_not_keep_patients(adult, request, who):
    with pytest.raises(PermissionDenied):
        held(request.getfixturevalue(who), adult, date(2025, 3, 14))


@pytest.mark.django_db
def test_hold_case_patient_uses_only_calendar_years(keeper_without_grant, adult):
    for collected, expected in (
        (date(1969, 12, 31), None),
        (date(1970, 1, 1), 1),
        (date(1970, 3, 15), 1),
        (date(1970, 12, 31), 1),
    ):
        assert held(keeper_without_grant, adult, collected).age_range_upper_years == expected


@pytest.mark.django_db
@pytest.mark.parametrize("value", [datetime(2025, 3, 14, 9, 0), "2025-03-14"])
def test_hold_case_patient_refuses_a_collection_day_that_is_not_a_date(keeper, adult, value):
    with pytest.raises(ValidationError) as raised:
        held(keeper, adult, value)
    assert "collected_on" in raised.value.message_dict


@pytest.mark.django_db
def test_hold_case_patient_refuses_an_inactive_patient(keeper, adult):
    set_patient_status(
        actor=keeper,
        patient_id=adult.pk,
        expected_revision=adult.revision,
        is_active=False,
        reason="Recorded twice",
    )
    with pytest.raises(ValidationError) as raised:
        held(keeper, adult, date(2025, 3, 14))
    assert "patient" in raised.value.message_dict


@pytest.mark.django_db
def test_hold_case_patient_checks_the_revision_chosen(keeper, adult):
    with pytest.raises(ValidationError) as raised:
        held(keeper, adult, date(2025, 3, 14), expected_revision=adult.revision + 1)
    assert "patient" in raised.value.message_dict
    assert held(keeper, adult, date(2025, 3, 14), expected_revision=adult.revision).pk == adult.pk


@pytest.mark.django_db
def test_hold_case_patient_works_for_a_patient_recorded_in_the_same_transaction(keeper, female):
    with transaction.atomic():
        patient = record_patient(keeper, female, birth_date=date(1970, 3, 15))
        got = hold_case_patient(actor=keeper, patient_id=patient.pk, collected_on=date(2025, 3, 14))
    assert (got.age_range_upper_years, got.age_estimated) == (55, False)


@pytest.mark.django_db(transaction=True)
def test_hold_case_patient_outside_a_transaction_is_refused(keeper, female):
    patient = record_patient(keeper, female)
    assert not connection.in_atomic_block
    with pytest.raises(RuntimeError):
        hold_case_patient(actor=keeper, patient_id=patient.pk, collected_on=date(2025, 3, 14))


@pytest.mark.django_db(transaction=True)
def test_a_concurrent_update_of_a_held_case_patient_waits_for_the_holder(keeper, female):
    patient = record_patient(keeper, female, birth_date=date(1970, 3, 15))
    started, release = threading.Event(), threading.Event()
    holder = Worker(
        holding(
            lambda: hold_case_patient(
                actor=keeper, patient_id=patient.pk, collected_on=date(2025, 3, 14)
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(30)
    writer = Worker(
        lambda: update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=patient.revision,
            reason="r",
            city="Zzelsewhere",
        )
    ).start()
    try:
        assert waiting(writer)
    finally:
        release.set()
    assert isinstance(holder.join(), CasePatient)
    done = writer.join()
    assert not isinstance(done, Exception), repr(done)
    assert done.revision == patient.revision + 1


def locked_by_another_connection(pk):
    """Whether a FOR UPDATE NOWAIT on the patient row, on its own connection, is refused."""
    outcome = []

    def probe():
        try:
            with transaction.atomic():
                Patient.objects.select_for_update(nowait=True).get(pk=pk)
            outcome.append(False)
        except DatabaseError:
            outcome.append(True)

    Worker(probe).start().join()
    return outcome[0]


def hold_holders(user, mrn, value=VALUE):
    return hold_identifier_holders(actor=user, identifiers=[(mrn.pk, "Example Hospital", value)])


@pytest.mark.django_db(transaction=True)
def test_hold_identifier_holders_returns_nothing_and_holds_each_active_holder(keeper, female, mrn):
    holder = record_patient(keeper, female, [(mrn, "Example Hospital", VALUE)])
    other = record_patient(keeper, female, [(mrn, "Example Hospital", "DEMO-R3-0002")])
    with transaction.atomic():
        assert hold_holders(keeper, mrn) is None
        # The probe runs on another connection while this transaction is open.
        assert locked_by_another_connection(holder.pk)
        assert not locked_by_another_connection(other.pk)


@pytest.mark.django_db(transaction=True)
def test_hold_identifier_holders_leaves_an_inactive_identifier_or_patient_unlocked(
    keeper, female, mrn
):
    retired = record_patient(keeper, female, [(mrn, "Example Hospital", VALUE)])
    gone = record_patient(keeper, female, [(mrn, "Example Hospital", "DEMO-R3-0003")])
    retired.identifiers.update(is_active=False)
    set_patient_status(
        actor=keeper,
        patient_id=gone.pk,
        expected_revision=gone.revision,
        is_active=False,
        reason="Recorded twice",
    )
    with transaction.atomic():
        hold_holders(keeper, mrn)
        hold_holders(keeper, mrn, "DEMO-R3-0003")
        assert not locked_by_another_connection(retired.pk)
        assert not locked_by_another_connection(gone.pk)


@pytest.mark.django_db(transaction=True)
def test_a_status_change_of_a_held_holder_waits_for_the_holding_transaction(keeper, female, mrn):
    holder = record_patient(keeper, female, [(mrn, "Example Hospital", VALUE)])
    started, release = threading.Event(), threading.Event()
    holding_worker = Worker(holding(lambda: hold_holders(keeper, mrn), started, release)).start()
    assert started.wait(30)
    change = Worker(
        lambda: set_patient_status(
            actor=keeper,
            patient_id=holder.pk,
            expected_revision=holder.revision,
            is_active=False,
            reason="Recorded twice",
        )
    ).start()
    try:
        assert waiting(change)
    finally:
        release.set()
    assert holding_worker.join() is None
    assert change.join().is_active is False


@pytest.mark.django_db
def test_hold_identifier_holders_is_refused_to_billing(billing, mrn):
    with pytest.raises(PermissionDenied):
        with transaction.atomic():
            hold_holders(billing, mrn)


@pytest.mark.django_db(transaction=True)
def test_hold_identifier_holders_outside_a_transaction_is_refused(keeper, mrn):
    with pytest.raises(RuntimeError):
        hold_holders(keeper, mrn)


# --- The seed's patients -------------------------------------------------------------------------


@pytest.fixture
def seeded(monkeypatch):
    """The contexts the patients seed ran with during a full demo seed."""
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    seen = []
    real = patients_seed.seed_records

    def spy(ctx):
        real(ctx)
        seen.append(ctx)

    monkeypatch.setattr(patients_seed, "seed_records", spy)
    return seen


@pytest.mark.django_db
def test_the_seed_publishes_the_active_demonstration_patients_in_id_order(seeded):
    call_command("seed_demo", verbosity=0)
    (ctx,) = seeded
    expected = tuple(
        Patient.objects.filter(is_active=True, is_demonstration=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    assert (
        ctx.created["patients"] == expected
        and len(expected) == len(patients_seed.DEMO_PATIENTS) - 1
    )
    assert not Patient.objects.get(family_name="Demo-Nakamura").is_active
    assert Patient.objects.get(family_name="Demo-Nakamura").pk not in expected


@pytest.mark.django_db
def test_a_rerun_that_records_nothing_publishes_the_same_patients(seeded):
    call_command("seed_demo", verbosity=0)
    call_command("seed_demo", verbosity=0)
    first, second = seeded
    assert second.created["patients"] == first.created["patients"] != ()


@pytest.mark.django_db
def test_without_the_seed_accounts_the_seed_publishes_no_patients():
    ctx = SeedContext(password=PASSWORD)
    patients_seed.seed_records(ctx)
    assert ctx.created["patients"] == ()
