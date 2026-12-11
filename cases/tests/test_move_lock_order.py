"""The written lock order has no exception on the refusal path (review CC-14): a move whose patient
changed since the page showed it is refused before any lock outside the order (a sex value the
patient changed to) is taken; with the review's controls that an accession of either patient waits
for a move. The independent review's tests adopted. Synthetic data only."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue
from threading import get_ident

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests.conftest import *  # noqa: F403 - synthetic accession fixtures
from cases.tests.issued import move_case
from catalog.models import SexValue
from patients import services as patient_services
from patients.models import Patient

pytestmark = pytest.mark.django_db(transaction=True)


def other_connection(task):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '15s'")
        return task()
    finally:
        connections.close_all()


@pytest.fixture
def destination(supervisor, female):
    patient = patient_services.create_patient(
        actor=supervisor,
        sex=female,
        family_name="Example",
        given_names="Orchid",
        birth_date=date(1984, 7, 6),
    )
    return Patient.objects.get(pk=patient.pk)


def move(actor, case, source, destination):
    return move_case(
        actor=actor,
        case_id=case.pk,
        expected_revision=case.revision,
        from_patient=source.pk,
        from_revision=source.revision,
        to_patient=destination.pk,
        to_revision=destination.revision,
        reason="Move the synthetic accession to the intended patient.",
    )


def test_stale_destination_is_refused_before_acquiring_a_different_sex_value_lock(
    supervisor,
    accessioner,
    accession_args,
    patient,
    destination,
    unknown_sex,
    make_user,
    monkeypatch,
):
    case = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    editor = make_user("review-patient-editor", "supervisor", grant=True)
    mover_thread = get_ident()
    first_sex = destination.sex_id
    sex_locks = []
    real_share_lock = patient_services.share_lock

    def correct_destination():
        return patient_services.update_patient(
            actor=editor,
            patient_id=destination.pk,
            expected_revision=destination.revision,
            reason="Confirm the corrected demographic value.",
            sex=unknown_sex.pk,
        )

    with ThreadPoolExecutor(max_workers=1) as worker:

        def record_lock(model, ids, **options):
            result = real_share_lock(model, ids, **options)
            if model is SexValue and get_ident() == mover_thread:
                sex_locks.extend(ids)
                if len(sex_locks) == 1 and ids == [first_sex]:
                    # The mover has locked the reference value it initially read. The patient
                    # rows are still available for another staff member's correction.
                    worker.submit(other_connection, correct_destination).result(timeout=20)
            return result

        monkeypatch.setattr(patient_services, "share_lock", record_lock)
        with pytest.raises(ValidationError, match="changed"):
            move(supervisor, case, patient, destination)

    destination.refresh_from_db()
    assert destination.sex_id == unknown_sex.pk
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk
    assert not CaseCorrection.objects.filter(case=case).exists()
    assert first_sex in sex_locks
    assert unknown_sex.pk not in sex_locks, (
        "The stale move acquired the replacement sex value after taking the patient locks."
    )


@pytest.mark.parametrize("receiving", ["source", "destination"])
def test_accession_of_either_patient_waits_for_move_and_keeps_separate_case_numbers(
    receiving, supervisor, accessioner, accession_args, patient, destination
):
    case = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    receiving_patient = {"source": patient, "destination": destination}[receiving]
    args = accession_args(patient=receiving_patient)
    backend = Queue()

    def receive():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            backend.put(cursor.fetchone()[0])
        return accession_case(actor=accessioner, **args)

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            move(supervisor, case, patient, destination)
            receiving_case = worker.submit(other_connection, receive)
            worker_pid = backend.get(timeout=10)
            deadline = time.monotonic() + 10
            with connection.cursor() as cursor:
                while time.monotonic() < deadline:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker_pid]
                    )
                    if cursor.fetchone()[0]:
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail("The new accession did not wait for the move's patient lock")
        added = receiving_case.result(timeout=20)

    case.refresh_from_db()
    new_case = Case.objects.get(pk=added.pk)
    assert case.patient_id == destination.pk
    assert new_case.patient_id == receiving_patient.pk
    assert case.number != new_case.number
    assert CaseCorrection.objects.filter(case=case, kind="move").count() == 1
