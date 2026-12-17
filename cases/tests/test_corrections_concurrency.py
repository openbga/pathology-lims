"""Corrections, moves and cancellations against concurrent work, on independent PostgreSQL
connections with the real services: whichever commits first, the other decides from what it
committed, and no two orders deadlock. Synthetic data only."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections, transaction

from accounts.models import User
from cases.models import Case, CaseCorrection
from cases.services import accession_case, lock_case_parts
from cases.tests import issued
from patients.models import Patient
from patients.services import create_patient, update_patient

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "The requisition was read wrongly at receipt."


def in_thread(function, *args, **kwargs):
    def run():
        try:
            return function(*args, **kwargs)
        finally:
            connections.close_all()

    return run


def waits(future, seconds=1.0):
    time.sleep(seconds)
    return not future.done()


def fresh(user):
    return User.objects.get(pk=user.pk)


@pytest.fixture
def case(accessioner, accession_args):
    return Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)


@pytest.fixture
def other_patient(supervisor, female):
    made = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzother",
        given_names="Qqother",
        birth_date=date(1985, 2, 2),
    )
    return Patient.objects.get(pk=made.pk)


def details_of(case, **changes):
    details = {
        "site": case.site_id,
        "ordering_clinician": case.ordering_clinician_id,
        "submitter_reference": case.submitter_reference,
        "priority": case.priority_id,
        "collected_on": case.collected_on,
        "collected_time": case.collected_time,
        "received_at": case.received_at,
        "received_by": case.received_by_id,
        "received_via": case.received_via,
        "clinical_history": case.clinical_history,
        "clinical_diagnosis": case.clinical_diagnosis,
        "requisition_codes": case.requisition_codes,
    }
    details.update(changes)
    return details


def move(supervisor, case, patient, target):
    return issued.move_case(
        actor=fresh(supervisor),
        case_id=case.pk,
        expected_revision=case.revision,
        from_patient=patient.pk,
        from_revision=patient.revision,
        to_patient=target.pk,
        to_revision=target.revision,
        reason=REASON,
    )


def test_work_that_waits_for_a_cancellation_is_refused(accessioner, supervisor, case):
    def work():
        with transaction.atomic():
            lock_case_parts(actor=fresh(supervisor), case_id=case.pk)

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            issued.cancel_case(
                actor=fresh(accessioner),
                case_id=case.pk,
                expected_revision=case.revision,
                expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
                reason=REASON,
            )
            working = worker.submit(in_thread(work))
            assert waits(working)
        with pytest.raises(ValidationError) as refused:
            working.result(timeout=20)
    # The one refusal of a closed case (sign-out's fit with this item), naming its stage.
    assert refused.value.code == "closed" and refused.value.params == {"stage": "cancelled"}
    assert "it is Cancelled" in str(refused.value)


def test_a_cancellation_waits_for_work_under_way(accessioner, supervisor, case):
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            lock_case_parts(actor=fresh(supervisor), case_id=case.pk)
            cancelling = worker.submit(
                in_thread(
                    issued.cancel_case,
                    actor=fresh(accessioner),
                    case_id=case.pk,
                    expected_revision=case.revision,
                    expected_patient=case.patient_id,
                    reason=REASON,
                )
            )
            assert waits(cancelling)
        cancelling.result(timeout=20)
    assert Case.objects.get(pk=case.pk).cancelled_at is not None


def test_a_move_and_a_new_collection_day_at_once(
    accessioner, supervisor, case, patient, other_patient
):
    gate = Barrier(2)

    def moving():
        gate.wait(timeout=10)
        try:
            move(supervisor, case, patient, other_patient)
            return "moved"
        except ValidationError:
            return "refused"

    def correcting():
        gate.wait(timeout=10)
        try:
            issued.correct_case(
                actor=fresh(accessioner),
                case_id=case.pk,
                expected_revision=case.revision,
                expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
                reason=REASON,
                **details_of(case, collected_on=case.collected_on - timedelta(days=30)),
            )
            return "corrected"
        except ValidationError:
            return "refused"

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = sorted(
            f.result(timeout=60)
            for f in [workers.submit(in_thread(moving)), workers.submit(in_thread(correcting))]
        )
    assert outcomes in (["moved", "refused"], ["corrected", "refused"])
    assert CaseCorrection.objects.count() == 1


def test_two_moves_of_one_case(supervisor, case, patient, other_patient, female):
    third = Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=female, family_name="Zzthird", birth_date=date(1990, 1, 1)
        ).pk
    )
    gate = Barrier(2)

    def moving(target):
        gate.wait(timeout=10)
        try:
            move(supervisor, case, patient, target)
            return target.pk
        except ValidationError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [
            f.result(timeout=60)
            for f in [
                workers.submit(in_thread(moving, other_patient)),
                workers.submit(in_thread(moving, third)),
            ]
        ]
    moved = [pk for pk in results if pk is not None]
    assert len(moved) == 1
    assert Case.objects.get(pk=case.pk).patient_id == moved[0]


def test_a_patient_corrected_while_a_move_names_it(supervisor, case, patient, other_patient):
    gate = Barrier(2)

    def moving():
        gate.wait(timeout=10)
        try:
            move(supervisor, case, patient, other_patient)
            return "moved"
        except ValidationError:
            return "refused"

    def correcting_patient():
        gate.wait(timeout=10)
        update_patient(
            actor=fresh(supervisor),
            patient_id=other_patient.pk,
            expected_revision=other_patient.revision,
            reason="Spelling of the invented name",
            given_names="Qqcorrected",
        )
        return "corrected"

    with ThreadPoolExecutor(max_workers=2) as workers:
        moved = workers.submit(in_thread(moving))
        corrected = workers.submit(in_thread(correcting_patient))
        outcome = moved.result(timeout=60)
        assert corrected.result(timeout=60) == "corrected"
    # Either the move went first (the patient's correction then waited for it), or the move saw a
    # patient changed since its page showed it and was refused.
    current = Case.objects.get(pk=case.pk)
    assert (outcome == "moved") == (current.patient_id == other_patient.pk)


def test_crossing_moves_never_deadlock(
    accessioner, supervisor, accession_args, case, patient, other_patient
):
    second = Case.objects.get(
        pk=accession_case(actor=accessioner, **accession_args(patient=other_patient)).pk
    )
    gate = Barrier(2)
    problems = []

    def moving(which, source, target):
        gate.wait(timeout=10)
        try:
            move(supervisor, which, source, target)
        except ValidationError:
            pass
        except OperationalError as exc:
            problems.append(repr(exc))

    with ThreadPoolExecutor(max_workers=2) as workers:
        for future in [
            workers.submit(in_thread(moving, case, patient, other_patient)),
            workers.submit(in_thread(moving, second, other_patient, patient)),
        ]:
            future.result(timeout=60)
    assert not problems, problems
