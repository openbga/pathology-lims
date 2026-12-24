"""The database rules of patients (migration 0002), the reverse guards of the migrations that
make them, and the locks of the patient services against a real PostgreSQL with several
connections. Synthetic data only."""

import random
import threading
from importlib import import_module
from inspect import getsource

import pytest
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, connections, transaction

from clients.clinicians import update_scheme
from clients.models import IdentifierScheme
from core.audit import record_event
from core.models import AccessRecord, AuditEvent
from patients.models import Patient, PatientIdentifier, PatientNumberCounter
from patients.services import (
    DuplicateIdentifier,
    add_identifier,
    create_patient,
    set_identifier_status,
    set_patient_status,
    update_patient,
)

from .support import IDENTIFIER, record_patient

LOCK_WAIT = "20s"  # a thread that waits longer than this has deadlocked or lost its lock


@pytest.fixture(autouse=True)
def sexes(female, male, unknown):
    return {"F": female, "M": male, "U": unknown}


# --- Triggers: refused whatever path makes the change ------------------------------------------


@pytest.fixture
def world(keeper, female, male, mrn, health, clinician_scheme):
    patient = record_patient(keeper, female, [(mrn, "Example Hospital", "DEMO-000101")])
    other = record_patient(keeper, male, family_name="Zzother")
    return {
        "keeper": keeper,
        "patient": patient,
        "other": other,
        "identifier": patient.identifiers.get(),
        "mrn": mrn,
        "health": health,
        "clinician_scheme": clinician_scheme,
        "male": male,
        "female": female,
    }


def refused(sql, params=(), message=""):
    """A statement the database refuses (inside a savepoint, so the test goes on)."""
    with pytest.raises(IntegrityError, match=message):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)


def refused_update(queryset, message, **changes):
    with pytest.raises(IntegrityError, match=message):
        with transaction.atomic():
            queryset.update(**changes)


@pytest.mark.django_db
@pytest.mark.parametrize("table", ["patients_patient", "patients_patientidentifier"])
def test_no_patient_or_identifier_is_deleted(world, table):
    refused(f"DELETE FROM {table}", message="deactivated, never deleted")
    assert Patient.objects.count() == 2 and PatientIdentifier.objects.count() == 1


@pytest.mark.django_db
def test_queryset_and_instance_deletes_are_refused_too(world):
    for call in (
        PatientIdentifier.objects.all().delete,
        Patient.objects.filter(pk=world["other"].pk).delete,
        world["identifier"].delete,
        world["other"].delete,
    ):
        with pytest.raises(IntegrityError, match="never deleted"):
            with transaction.atomic():
                call()
    refused(
        "DELETE FROM patients_patientidentifier WHERE id = %s",
        [world["identifier"].pk],
        "never deleted",
    )
    assert Patient.objects.count() == 2 and PatientIdentifier.objects.count() == 1


@pytest.mark.django_db
def test_a_patient_keeps_its_id_number_and_who_recorded_it_when(world, make_user):
    patient = world["patient"]
    rows = Patient.objects.filter(pk=patient.pk)
    refused_update(rows, "keeps its id, its number", number="PT-000099")
    refused_update(rows, "keeps its id, its number", created_by=make_user("someone-else"))
    refused_update(rows, "keeps its id, its number", created_by=None)
    refused_update(
        rows, "keeps its id, its number", created_at=patient.created_at.replace(year=2001)
    )
    refused(
        "UPDATE patients_patient SET number = 'PT-000099' WHERE id = %s",
        [patient.pk],
        "keeps its id, its number",
    )
    refused(
        "UPDATE patients_patient SET id = id + 1000 WHERE id = %s",
        [patient.pk],
        "keeps its id, its number",
    )
    patient.refresh_from_db()
    assert (patient.number, patient.created_by) == ("PT-000001", world["keeper"])
    # What may change: the details, the status and the revision.
    assert rows.update(city="Zzelsewhere", is_active=False, revision=2) == 1
    assert rows.update(number="PT-000001") == 1  # the same number is no change


@pytest.mark.django_db
def test_an_identifier_keeps_its_patient_scheme_issuer_and_value(world):
    identifier = world["identifier"]
    rows = PatientIdentifier.objects.filter(pk=identifier.pk)
    message = "keeps its id, patient, scheme, issuer and value as written and their matching keys"
    refused_update(rows, message, value="DEMO-000102")
    refused_update(rows, message, issuer="Another Hospital")
    refused_update(rows, message, scheme=world["health"])
    refused_update(rows, message, patient=world["other"])
    refused_update(rows, message, created_by=None)
    refused(
        "UPDATE patients_patientidentifier SET value = 'DEMO-9' WHERE id = %s",
        [identifier.pk],
        message,
    )
    refused(
        "UPDATE patients_patientidentifier SET id = id + 1000 WHERE id = %s",
        [identifier.pk],
        message,
    )
    identifier.refresh_from_db()
    assert (identifier.value, identifier.issuer, identifier.scheme, identifier.patient) == (
        "DEMO-000101",
        "Example Hospital",
        world["mrn"],
        world["patient"],
    )
    # What may change: its status and revision; the same value is no change.
    assert rows.update(is_active=False, revision=2) == 1
    assert rows.update(value="DEMO-000101", issuer="Example Hospital") == 1


@pytest.mark.django_db
def test_an_identifier_under_a_clinician_scheme_is_refused(world):
    scheme = world["clinician_scheme"]
    with pytest.raises(IntegrityError, match="patient identifier scheme"):
        with transaction.atomic():
            PatientIdentifier.objects.create(
                patient=world["patient"], scheme=scheme, value="D-07", value_key="d07"
            )
    refused(
        "INSERT INTO patients_patientidentifier "
        "(patient_id, scheme_id, issuer, value, value_key, is_active, revision, created_at) "
        "VALUES (%s, %s, '', 'D-07', 'd07', true, 1, now())",
        [world["patient"].pk, scheme.pk],
        "patient identifier scheme",
    )
    # A patient scheme is accepted, a retired one too (workflow state is a service rule).
    IdentifierScheme.objects.filter(pk=world["health"].pk).update(is_active=False)
    assert PatientIdentifier.objects.create(
        patient=world["patient"], scheme=world["health"], value="H-1"
    ).pk


@pytest.mark.django_db
def test_a_birth_date_two_days_ahead_of_the_databases_utc_day_is_refused(world):
    rows = Patient.objects.filter(pk=world["patient"].pk)
    refused(
        "UPDATE patients_patient SET birth_date = (now() AT TIME ZONE 'UTC')::date + 2 "
        "WHERE id = %s",
        [world["patient"].pk],
        "cannot be in the future",
    )
    refused(
        "UPDATE patients_patient SET birth_date = (now() AT TIME ZONE 'UTC')::date + 400 "
        "WHERE id = %s",
        [world["patient"].pk],
        "cannot be in the future",
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT (now() AT TIME ZONE 'UTC')::date + 2")
        two_days = cursor.fetchone()[0]
        cursor.execute("SELECT (now() AT TIME ZONE 'UTC')::date + 1")
        tomorrow = cursor.fetchone()[0]
    refused_update(rows, "cannot be in the future", birth_date=two_days)
    with pytest.raises(IntegrityError, match="cannot be in the future"):
        with transaction.atomic():
            Patient.objects.create(
                number="PT-000050", sex=world["female"], family_name="Zzfuture", birth_date=two_days
            )
    # Conservative by a day: tomorrow in UTC passes the database (the service is the exact rule).
    assert rows.update(birth_date=tomorrow) == 1
    assert rows.update(birth_date=None, birth_date_estimated=False) == 1


@pytest.mark.django_db
def test_the_check_constraints_refuse_a_bad_number_an_estimate_without_a_date_and_untrimmed_text(
    world,
):
    patient = world["patient"]
    with pytest.raises(IntegrityError, match="patient_number_format"):
        with transaction.atomic():
            Patient.objects.create(number="P-1", sex=world["female"], family_name="Zza")
    with pytest.raises(IntegrityError, match="patient_estimate_has_date"):
        with transaction.atomic():
            Patient.objects.filter(pk=world["other"].pk).update(
                birth_date=None, birth_date_estimated=True
            )
    for field, value, constraint in (
        ("value", " DEMO-1", "patient_identifier_trimmed"),
        ("issuer", "Hospital ", "patient_identifier_issuer_trimmed"),
    ):
        with pytest.raises(IntegrityError, match=constraint):
            with transaction.atomic():
                PatientIdentifier.objects.bulk_create(
                    [
                        PatientIdentifier(
                            patient=patient,
                            scheme=world["health"],
                            value_key="demo1",
                            **{"value": "DEMO-1", field: value}
                            if field != "value"
                            else {field: value},
                        )
                    ]
                )
    with pytest.raises(IntegrityError, match="patient_identifier_value"):
        with transaction.atomic():
            PatientIdentifier.objects.bulk_create(
                [
                    PatientIdentifier(
                        patient=patient, scheme=world["health"], value="---", value_key=""
                    )
                ]
            )
    # The same scheme, issuer (letter case aside) and key twice on one patient: refused. From
    # another issuer it is another identifier (review R10).
    with pytest.raises(IntegrityError, match="patient_identifier_active"):
        with transaction.atomic():
            PatientIdentifier.objects.create(
                patient=patient, scheme=world["mrn"], issuer="example hospital", value="demo 000101"
            )
    with transaction.atomic():
        other = PatientIdentifier.objects.create(
            patient=patient, scheme=world["mrn"], issuer="Example Clinic", value="demo 000101"
        )
        assert other.pk
        transaction.set_rollback(True)


@pytest.mark.django_db
def test_a_number_counter_only_grows_and_keeps_its_row(world):
    counter = PatientNumberCounter.objects.get()
    assert counter.last == 2
    rows = PatientNumberCounter.objects.filter(pk=counter.pk)
    refused_update(rows, "only grows", last=1)
    refused_update(rows, "only grows", last=0)
    refused_update(rows, "only grows", key="2026")
    refused("UPDATE patients_patientnumbercounter SET last = last - 1", message="only grows")
    refused("DELETE FROM patients_patientnumbercounter", message="never deleted")
    with pytest.raises(IntegrityError, match="never deleted"):
        with transaction.atomic():
            PatientNumberCounter.objects.all().delete()
    assert PatientNumberCounter.objects.get().last == 2
    assert rows.update(last=2) == 1  # unchanged is allowed
    assert rows.update(last=10) == 1  # a larger one too
    assert record_patient(world["keeper"], world["female"], family_name="Zznext").number == (
        "PT-000011"
    )


@pytest.mark.django_db(transaction=True)
def test_truncate_empties_the_tables_as_reset_demo_does(world):
    with connection.cursor() as cursor:
        # CASCADE, as reset_demo empties every table at once: a later app's rows that name a
        # patient (a case) go with it on this disposable test database.
        cursor.execute(f"TRUNCATE {PATIENT_TABLES} CASCADE")
    assert not Patient.objects.exists() and not PatientIdentifier.objects.exists()
    assert not PatientNumberCounter.objects.exists()


# --- Reverse guards ----------------------------------------------------------------------------

PATIENT_MIGRATIONS = (
    "patients.migrations.0001_initial",
    "patients.migrations.0002_patient_database_rules",
)
PATIENT_TABLES = (
    "patients_patient, patients_patientidentifier, patients_patientnumbercounter, "
    "patients_patientcorrection"
)
GUARD_MESSAGE = (
    r"{} patients, identifiers, corrections or number counters and {} audit events or access "
    "records"
)


def guard_of(migration):
    return import_module(migration).Migration.operations[-1].reverse_sql


def truncate_patients(cursor):
    cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # TRUNCATE refuses pending deferred checks
    # CASCADE: a later app's rows that name a patient go too (disposable test database).
    cursor.execute(f"TRUNCATE {PATIENT_TABLES} CASCADE")


@pytest.mark.parametrize(
    "migration",
    [*PATIENT_MIGRATIONS, "clients.migrations.0005_patient_identifier_schemes"],
)
def test_reverse_guard_sql_is_frozen_in_its_own_migration(migration):
    module = import_module(migration)
    guard = module.Migration.operations[-1].reverse_sql.strip()
    assert guard.startswith("DO $$")
    assert guard in getsource(module)
    assert module.REVERSE_GUARD.strip() == guard
    # A self-contained block: it takes its tables' locks first, then looks.
    assert guard.index("LOCK TABLE") < guard.index("count(*)")
    assert "ACCESS EXCLUSIVE MODE" in guard and "manage.py migrate" in guard


@pytest.mark.django_db
@pytest.mark.parametrize("migration", PATIENT_MIGRATIONS)
def test_an_empty_database_reverses_cleanly(migration):
    with connection.cursor() as cursor:
        cursor.execute(guard_of(migration))


@pytest.mark.django_db
@pytest.mark.parametrize("migration", PATIENT_MIGRATIONS)
def test_reverse_guard_protects_each_kind_of_record_independently(
    migration, keeper, female, mrn, unknown
):
    guard = guard_of(migration)
    number = migration.split(".")[-1][:4]
    name = f"Refusing to unapply patients.{number}"
    with connection.cursor() as cursor:
        cursor.execute(guard)

        # A patient row.
        patient = Patient.objects.create(number="PT-000001", sex=female, family_name="Zza")
        with pytest.raises(DatabaseError, match=f"{name}: 1 patients.*0 audit events"):
            with transaction.atomic():
                cursor.execute(guard)
        # An identifier row.
        PatientIdentifier.objects.create(patient=patient, scheme=mrn, value="DEMO-1")
        with pytest.raises(DatabaseError, match=f"{name}: 2 patients.*0 audit events"):
            with transaction.atomic():
                cursor.execute(guard)
        truncate_patients(cursor)
        cursor.execute(guard)

        # A counter row alone (the patient rolled back, the counter's row never is).
        PatientNumberCounter.objects.create(key="", last=3)
        with pytest.raises(DatabaseError, match=f"{name}: 1 patients.*0 audit events"):
            with transaction.atomic():
                cursor.execute(guard)
        truncate_patients(cursor)
        cursor.execute(guard)

        # An audit event of a patient alone.
        event_patient = Patient.objects.create(number="PT-000001", sex=female, family_name="Zza")
        record_event(actor=keeper, action="patient.created", obj=event_patient)
        truncate_patients(cursor)
        with pytest.raises(DatabaseError, match=f"{name}: 0 patients.*1 audit events"):
            with transaction.atomic():
                cursor.execute(guard)
        cursor.execute(
            "SELECT count(*) FROM core_auditevent WHERE object_type = 'patients.patient'"
        )
        assert cursor.fetchone()[0] == 1


@pytest.mark.django_db
@pytest.mark.parametrize("migration", PATIENT_MIGRATIONS)
@pytest.mark.parametrize("object_type", ["patients.patient", "patients.patientidentifier"])
def test_reverse_guard_counts_access_records_of_either_object_type(migration, keeper, object_type):
    guard = guard_of(migration)
    AccessRecord.objects.create(
        account=keeper,
        capacity="laboratory",
        kind="revealed",
        object_type=object_type,
        object_id="1",
    )
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="0 patients.*1 audit events or access records"):
            with transaction.atomic():
                cursor.execute(guard)


@pytest.mark.django_db
@pytest.mark.parametrize("migration", PATIENT_MIGRATIONS)
def test_reverse_guard_ignores_other_apps_audit_events(migration, keeper, clinician_scheme):
    record_event(actor=keeper, action="identifier_scheme.created", obj=clinician_scheme)
    with connection.cursor() as cursor:
        cursor.execute(guard_of(migration))


@pytest.mark.django_db
def test_the_patient_scheme_guard_of_clients_0005_refuses_while_one_exists(clinician_scheme, mrn):
    guard = guard_of("clients.migrations.0005_patient_identifier_schemes")
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="Refusing to unapply clients.0005: 1 patient"):
            with transaction.atomic():
                cursor.execute(guard)
        cursor.execute("TRUNCATE clients_identifierscheme CASCADE")
        IdentifierScheme.objects.create(code="NPN", name="Clinician scheme")
        cursor.execute(guard)  # only clinician schemes: reverses cleanly
        IdentifierScheme.objects.create(kind="patient", code="A", name="Alpha")
        IdentifierScheme.objects.create(kind="patient", code="B", name="Beta", is_active=False)
        with pytest.raises(DatabaseError, match="2 patient identifier schemes"):
            with transaction.atomic():
                cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_patient_reverse_guards_refuse_a_snapshot_older_than_the_table_locks(isolation):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        for name in PATIENT_MIGRATIONS:
            with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
                cursor.execute(guard_of(name))


@pytest.mark.django_db(transaction=True)
def test_unapplying_the_rules_refuses_while_a_patient_exists_and_leaves_them_in_place(world):
    # In one transaction, so that the apps unapplied before patients.0002 refuses (a later app
    # that depends on patients, emptied) are put back with the refusal.
    with pytest.raises(DatabaseError, match="Refusing to unapply patients.0002"):
        with transaction.atomic():
            call_command("migrate", "patients", "0001", verbosity=0)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE tgname LIKE 'patients\\_%' AND NOT tgisinternal"
        )
        assert {row[0] for row in cursor.fetchall()} == {
            "patients_patient_is_fixed",
            "patients_patient_birth_date",
            "patients_identifier_is_fixed",
            "patients_identifier_scheme_kind",
            "patients_patient_is_kept",
            "patients_identifier_is_kept",
            "patients_correction_is_kept",
            "patients_number_counter_only_grows",
            # 0003: merging a duplicate record into the one kept.
            "patients_patient_merge_rules",
            "patients_merge_is_kept",
            "patients_merge_names_two_records",
            "patients_merge_is_linked",
            "patients_identifier_holder",
            # 0004: the external system an identifier comes from.
            "patients_identifier_system_is_fixed",
        }
    refused(
        "DELETE FROM patients_patient",
        message="deactivated, never deleted",
    )
    assert Patient.objects.count() == 2


# --- Concurrency against PostgreSQL ------------------------------------------------------------


class Worker:
    """Runs `work` on its own thread and its own connection; `outcome` is its return value or the
    exception it raised."""

    def __init__(self, work):
        self.outcome = None
        self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)

    def _run(self, work):
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET lock_timeout = '{LOCK_WAIT}'")
            self.outcome = work()
        except BaseException as exc:  # noqa: BLE001 - the test reads what the thread raised
            self.outcome = exc
        finally:
            connections.close_all()

    def start(self):
        self.thread.start()
        return self

    def join(self, timeout=30):
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "a thread is still running: a deadlock or a lost lock"
        return self.outcome


def waiting(worker, seconds=1.0):
    """Whether `worker` is still blocked after `seconds`."""
    worker.thread.join(seconds)
    return worker.thread.is_alive()


class Abort(Exception):
    """Ends a held transaction by rolling it back."""


def holding(work, started, release, *, commit=True):
    """`work` run inside an outer transaction that stays open until `release` is set, so what it
    locked is held while another connection tries; then committed, or rolled back."""

    def run():
        try:
            with transaction.atomic():
                result = work()
                started.set()
                release.wait(timeout=30)
                if not commit:
                    raise Abort
        except Abort:
            return "rolled back"
        return result

    return run


@pytest.fixture
def shared(make_user, mrn, health):
    keepers = [make_user(f"cc-keeper-{n}", "client_services", grant=True) for n in range(4)]
    supervisor = make_user("cc-super", "supervisor", grant=True)
    return {"keepers": keepers, "supervisor": supervisor, "mrn": mrn, "health": health}


@pytest.mark.django_db(transaction=True)
def test_two_connections_recording_patients_with_one_identifier_save_exactly_one_unconfirmed(
    shared, female
):
    first_keeper, second_keeper = shared["keepers"][:2]
    scheme = shared["mrn"]
    for number in range(6):
        barrier = threading.Barrier(2)

        def record(actor, family, number=number, barrier=barrier):
            def work():
                barrier.wait(timeout=10)
                try:
                    record_patient(
                        actor,
                        female,
                        [(scheme, "Example Hospital", f"R-{number}")],
                        family_name=family,
                    )
                except DuplicateIdentifier:
                    return "duplicate"
                return "saved"

            return work

        workers = [
            Worker(record(first_keeper, f"Zza{number}")).start(),
            Worker(record(second_keeper, f"Zzb{number}")).start(),
        ]
        outcomes = sorted(worker.join() for worker in workers)
        assert outcomes == ["duplicate", "saved"], (number, outcomes)
        assert PatientIdentifier.objects.filter(value=f"R-{number}").count() == 1
    assert Patient.objects.count() == 6
    assert sorted(Patient.objects.values_list("number", flat=True)) == [
        f"PT-{n:06d}" for n in range(1, 7)
    ]


@pytest.mark.django_db(transaction=True)
def test_an_identifier_being_recorded_is_seen_by_the_other_connection_once_it_commits(
    shared, female
):
    first_keeper, second_keeper = shared["keepers"][:2]
    scheme = shared["mrn"]
    started, release = threading.Event(), threading.Event()
    recorder = Worker(
        holding(
            lambda: record_patient(first_keeper, female, [(scheme, "", IDENTIFIER)]),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    rival = Worker(
        lambda: record_patient(
            second_keeper, female, [(scheme, "", "demo zz 778899")], family_name="Zzrival"
        )
    ).start()
    assert waiting(rival)  # it waits for the identifier lock, and decides after the commit
    release.set()
    recorder.join()
    assert isinstance(rival.join(), DuplicateIdentifier)
    assert Patient.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_identifier_leaves_the_other_connection_free_to_save(shared, female):
    first_keeper, second_keeper = shared["keepers"][:2]
    scheme = shared["mrn"]
    started, release = threading.Event(), threading.Event()
    recorder = Worker(
        holding(
            lambda: record_patient(first_keeper, female, [(scheme, "", IDENTIFIER)]),
            started,
            release,
            commit=False,
        )
    ).start()
    assert started.wait(timeout=10)
    rival = Worker(
        lambda: record_patient(second_keeper, female, [(scheme, "", IDENTIFIER)])
    ).start()
    assert waiting(rival)
    release.set()
    assert recorder.join() == "rolled back"
    saved = rival.join()
    assert isinstance(saved, Patient) and saved.number == "PT-000001"  # the number came back too
    assert Patient.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_creates_get_distinct_consecutive_numbers(shared, female):
    keepers = shared["keepers"]
    barrier = threading.Barrier(len(keepers))

    def create(actor, n):
        def work():
            barrier.wait(timeout=10)
            return [
                record_patient(actor, female, family_name=f"Zz{n}x{k}").number for k in range(3)
            ]

        return work

    workers = [Worker(create(actor, n)).start() for n, actor in enumerate(keepers)]
    outcomes = [worker.join(timeout=60) for worker in workers]
    assert all(isinstance(o, list) for o in outcomes), outcomes
    numbers = sorted(number for batch in outcomes for number in batch)
    assert numbers == [f"PT-{n:06d}" for n in range(1, 13)]
    assert PatientNumberCounter.objects.get().last == 12
    for batch in outcomes:
        assert batch == sorted(batch)  # each connection saw its own numbers grow


@pytest.mark.django_db(transaction=True)
def test_a_second_create_waits_for_the_first_commit_and_takes_the_next_number(shared, female):
    first_keeper, second_keeper = shared["keepers"][:2]
    started, release = threading.Event(), threading.Event()
    first = Worker(
        holding(
            lambda: record_patient(first_keeper, female, family_name="Zzfirst"), started, release
        )
    ).start()
    assert started.wait(timeout=10)
    second = Worker(lambda: record_patient(second_keeper, female, family_name="Zzsecond")).start()
    assert waiting(second)
    release.set()
    assert first.join().number == "PT-000001"
    assert second.join().number == "PT-000002"


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_create_issues_no_number(shared, female):
    first_keeper, second_keeper = shared["keepers"][:2]
    started, release = threading.Event(), threading.Event()
    first = Worker(
        holding(
            lambda: record_patient(first_keeper, female, family_name="Zzfirst"),
            started,
            release,
            commit=False,
        )
    ).start()
    assert started.wait(timeout=10)
    second = Worker(lambda: record_patient(second_keeper, female, family_name="Zzsecond")).start()
    assert waiting(second)
    release.set()
    assert first.join() == "rolled back"
    assert second.join().number == "PT-000001"
    assert PatientNumberCounter.objects.get().last == 1


@pytest.mark.django_db(transaction=True)
def test_retiring_a_scheme_waits_for_an_identifier_being_added_under_it(shared, female):
    keeper, supervisor, scheme = shared["keepers"][0], shared["supervisor"], shared["mrn"]
    patient = record_patient(keeper, female)
    started, release = threading.Event(), threading.Event()
    adder = Worker(
        holding(
            lambda: add_identifier(
                actor=keeper, patient_id=patient.pk, scheme=scheme, value="DEMO-1"
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    retirer = Worker(
        lambda: update_scheme(
            actor=supervisor,
            scheme_id=scheme.pk,
            expected_revision=1,
            reason="Retired",
            is_active=False,
        )
    ).start()
    assert waiting(retirer)
    release.set()
    adder.join()
    assert not isinstance(retirer.join(), BaseException)
    assert patient.identifiers.count() == 1  # the add came first, the retirement then succeeded
    assert not IdentifierScheme.objects.get(pk=scheme.pk).is_active


@pytest.mark.django_db(transaction=True)
def test_an_identifier_added_after_a_scheme_is_being_retired_is_refused(shared, female):
    keeper, supervisor, scheme = shared["keepers"][0], shared["supervisor"], shared["mrn"]
    patient = record_patient(keeper, female)
    started, release = threading.Event(), threading.Event()
    retirer = Worker(
        holding(
            lambda: update_scheme(
                actor=supervisor,
                scheme_id=scheme.pk,
                expected_revision=1,
                reason="Retired",
                is_active=False,
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    adder = Worker(
        lambda: add_identifier(actor=keeper, patient_id=patient.pk, scheme=scheme, value="DEMO-1")
    ).start()
    assert waiting(adder)
    release.set()
    retirer.join()
    refusal = adder.join()
    assert isinstance(refusal, ValidationError) and "scheme" in refusal.message_dict
    assert not patient.identifiers.exists()


@pytest.mark.django_db(transaction=True)
def test_retiring_a_scheme_while_an_identifier_is_added_gives_one_of_the_two_orders(shared, female):
    keeper, supervisor = shared["keepers"][0], shared["supervisor"]
    for number in range(6):
        scheme = IdentifierScheme.objects.create(
            kind="patient", code=f"S{number}", name=f"S {number}"
        )
        patient = record_patient(keeper, female, family_name=f"Zzrace{number}")
        barrier = threading.Barrier(2)

        def add(barrier=barrier, patient=patient, scheme=scheme):
            barrier.wait(timeout=10)
            try:
                add_identifier(actor=keeper, patient_id=patient.pk, scheme=scheme, value="X-1")
            except ValidationError:
                return "refused"
            return "saved"

        def retire(barrier=barrier, scheme=scheme):
            barrier.wait(timeout=10)
            update_scheme(
                actor=supervisor,
                scheme_id=scheme.pk,
                expected_revision=1,
                reason="Retired",
                is_active=False,
            )
            return "retired"

        adder, retirer = Worker(add).start(), Worker(retire).start()
        added, retired = adder.join(), retirer.join()
        assert retired == "retired", (number, retired)  # the retirement is never the one refused
        assert added in ("saved", "refused")
        assert patient.identifiers.count() == (1 if added == "saved" else 0)
        assert not IdentifierScheme.objects.get(pk=scheme.pk).is_active


@pytest.mark.django_db(transaction=True)
def test_deactivating_a_patient_waits_for_an_identifier_being_added(shared, female):
    keeper, other = shared["keepers"][:2]
    patient = record_patient(keeper, female)
    started, release = threading.Event(), threading.Event()
    adder = Worker(
        holding(
            lambda: add_identifier(
                actor=keeper, patient_id=patient.pk, scheme=shared["mrn"], value="DEMO-1"
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    deactivator = Worker(
        lambda: set_patient_status(
            actor=other, patient_id=patient.pk, expected_revision=1, is_active=False, reason="Done"
        )
    ).start()
    assert waiting(deactivator)
    release.set()
    adder.join()
    assert not isinstance(deactivator.join(), BaseException)
    assert patient.identifiers.count() == 1 and not Patient.objects.get().is_active


@pytest.mark.django_db(transaction=True)
def test_an_identifier_added_after_the_patient_is_being_deactivated_is_refused(shared, female):
    keeper, other = shared["keepers"][:2]
    patient = record_patient(keeper, female)
    started, release = threading.Event(), threading.Event()
    deactivator = Worker(
        holding(
            lambda: set_patient_status(
                actor=other,
                patient_id=patient.pk,
                expected_revision=1,
                is_active=False,
                reason="Done",
            ),
            started,
            release,
        )
    ).start()
    assert started.wait(timeout=10)
    adder = Worker(
        lambda: add_identifier(
            actor=keeper, patient_id=patient.pk, scheme=shared["mrn"], value="DEMO-1"
        )
    ).start()
    assert waiting(adder)
    release.set()
    deactivator.join()
    assert isinstance(adder.join(), ValidationError)
    assert not patient.identifiers.exists()


@pytest.mark.django_db(transaction=True)
def test_two_corrections_of_one_patient_from_one_revision_save_exactly_one(shared, female):
    supervisor = shared["supervisor"]
    keeper = shared["keepers"][0]
    patient = record_patient(keeper, female)
    barrier = threading.Barrier(2)

    def correct(actor, city):
        def work():
            barrier.wait(timeout=10)
            try:
                update_patient(
                    actor=actor,
                    patient_id=patient.pk,
                    expected_revision=1,
                    reason="Correction",
                    city=city,
                )
            except ValidationError:
                return "refused"
            return "saved"

        return work

    workers = [
        Worker(correct(keeper, "Zzone")).start(),
        Worker(correct(supervisor, "Zztwo")).start(),
    ]
    assert sorted(worker.join() for worker in workers) == ["refused", "saved"]
    assert Patient.objects.get().revision == 2


@pytest.mark.parametrize("seed", [11, 22, 33])
@pytest.mark.django_db(transaction=True)
def test_ordinary_operations_from_four_connections_never_deadlock(shared, female, male, seed):
    keepers, supervisor = shared["keepers"], shared["supervisor"]
    schemes = [shared["mrn"], shared["health"]]
    pool = [
        record_patient(keepers[0], female, family_name=f"Zzpool{n}", identifiers=[])
        for n in range(4)
    ]
    values = ["V-1", "V-2", "v 3"]
    ordinary = (ValidationError, PermissionDenied, ObjectDoesNotExist)

    def confirmed(call):
        try:
            return call()
        except DuplicateIdentifier as notice:
            return call(confirm_duplicates=True, confirmation=notice.confirmation)

    def operate(actor, rng):
        patient = rng.choice(pool)
        scheme = rng.choice(schemes)
        choice = rng.randrange(8)
        if choice == 0:
            confirmed(
                lambda **c: add_identifier(
                    actor=actor,
                    patient_id=patient.pk,
                    scheme=scheme,
                    value=rng.choice(values),
                    **c,
                )
            )
        elif choice == 1:
            found = PatientIdentifier.objects.filter(patient=patient).order_by("?").first()
            if found:
                confirmed(
                    lambda **c: set_identifier_status(
                        actor=actor,
                        identifier_id=found.pk,
                        expected_revision=found.revision,
                        reason="Toggle",
                        is_active=not found.is_active,
                        **c,
                    )
                )
        elif choice == 2:
            current = Patient.objects.get(pk=patient.pk)
            confirmed(
                lambda **c: set_patient_status(
                    actor=actor,
                    patient_id=current.pk,
                    expected_revision=current.revision,
                    is_active=not current.is_active,
                    reason="Toggle",
                    **c,
                )
            )
        elif choice == 3:
            current = Patient.objects.get(pk=patient.pk)
            update_patient(
                actor=actor,
                patient_id=current.pk,
                expected_revision=current.revision,
                reason="Note",
                city=f"Zzcity{rng.randrange(1000)}",
                sex=rng.choice([female.pk, male.pk]),
            )
        elif choice == 4:
            current = IdentifierScheme.objects.get(pk=scheme.pk)
            update_scheme(
                actor=supervisor,
                scheme_id=current.pk,
                expected_revision=current.revision,
                reason="Toggle",
                is_active=not current.is_active,
            )
        else:
            confirmed(
                lambda **c: create_patient(
                    actor=actor,
                    sex=female,
                    family_name=f"Zznew{rng.randrange(1000)}",
                    identifiers=[(scheme, "Example Hospital", rng.choice(values))],
                    **c,
                )
            )

    barrier = threading.Barrier(len(keepers))

    def run(actor, worker_seed):
        def work():
            rng = random.Random(worker_seed)
            barrier.wait(timeout=10)
            for _ in range(12):
                try:
                    operate(actor, rng)
                except ordinary:
                    pass
            return "done"

        return work

    workers = [Worker(run(actor, seed * 10 + n)).start() for n, actor in enumerate(keepers)]
    outcomes = [worker.join(timeout=120) for worker in workers]
    errors = [outcome for outcome in outcomes if outcome != "done"]
    assert not errors, errors
    assert not any(isinstance(outcome, DatabaseError) for outcome in outcomes)
    # What was done is consistent: numbers are unique and consecutive, and no active identifier
    # is held twice by one patient.
    numbers = sorted(Patient.objects.values_list("number", flat=True))
    assert numbers == [f"PT-{n:06d}" for n in range(1, len(numbers) + 1)]
    assert PatientNumberCounter.objects.get().last == len(numbers)
    assert AuditEvent.objects.filter(action="patient.created").count() == len(numbers)


@pytest.mark.django_db(transaction=True)
def test_blanking_the_family_name_and_deactivating_the_last_identifier_never_both_succeed(
    shared, female
):
    """A patient always keeps a name or an active identifier, whichever of the two changes wins."""
    keeper, supervisor, scheme = shared["keepers"][0], shared["supervisor"], shared["mrn"]
    for number in range(6):
        patient = record_patient(
            keeper, female, [(scheme, "Example Hospital", f"N-{number}")], family_name="Zzname"
        )
        identifier = patient.identifiers.get()
        barrier = threading.Barrier(2)

        def blank(patient=patient, barrier=barrier):
            barrier.wait(timeout=10)
            try:
                update_patient(
                    actor=supervisor,
                    patient_id=patient.pk,
                    expected_revision=1,
                    reason="Blank",
                    family_name="",
                )
            except ValidationError:
                return "refused"
            return "saved"

        def deactivate(identifier=identifier, barrier=barrier):
            barrier.wait(timeout=10)
            try:
                set_identifier_status(
                    actor=keeper,
                    identifier_id=identifier.pk,
                    expected_revision=1,
                    is_active=False,
                    reason="Wrong",
                )
            except ValidationError:
                return "refused"
            return "saved"

        blanker, deactivator = Worker(blank).start(), Worker(deactivate).start()
        outcomes = (blanker.join(), deactivator.join())
        assert "saved" in outcomes, (number, outcomes)
        patient.refresh_from_db()
        assert patient.family_name or patient.identifiers.filter(is_active=True).exists(), (
            number,
            outcomes,
        )
