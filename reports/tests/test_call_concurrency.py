"""Prove the commit order on separate connections before a blocked writer proceeds."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from cases import corrections
from cases.models import Case, CaseCorrection
from cases.tests.test_correction_services import cancel, correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from clients.services import update_contact
from reports import calls, services
from reports.call_models import CallEntry
from reports.call_selectors import call_history, printable_calls
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_call_database import data, insert
from reports.tests.test_call_history import (
    REASON,
    events,
    outstanding,
    raising,
    recording,
    retracting,
    voiding,
)
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_delivery import affiliation
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from signout.services import assign_case

pytestmark = pytest.mark.django_db(transaction=True)


def test_duplicate_conversations_and_racing_correction_and_void_have_one_winner(
    assigned, signer, accessioner, supervisor, recipient
):
    flag = calls.raise_finding(**raising(signer, assigned))
    first = recording(accessioner, assigned, recipient, flag=flag)
    competing = recording(supervisor, assigned, recipient, flag=flag)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            target = calls.record_call(**first)
            pid, attempt = submit(pool, lambda: calls.record_call(**competing))
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(ValidationError, match="out of date"):
            attempt.result(timeout=WAIT)
        adjust = recording(supervisor, assigned, recipient, prior=target, read_back=True)
        void = voiding(accessioner, target)
        with transaction.atomic():
            head = calls.record_call(**adjust)
            pid, attempt = submit(pool, lambda: calls.void_call(**void))
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(ValidationError, match="out of date"):
            attempt.result(timeout=WAIT)
    assert list(CallEntry.objects.all()) == [flag, target, head]
    assert events().count() == 3 and not outstanding(signer, assigned)
    assert head.first_recorded_at == target.recorded_at


@pytest.mark.parametrize("log_first", [True, False])
def test_move_and_log_take_the_patient_then_the_case_even_when_database_times_tie(
    log_first, case, patient, other_patient, supervisor, accessioner, recipient, monkeypatch
):
    instant = calls._now()
    monkeypatch.setattr(calls, "_now", lambda: instant)
    monkeypatch.setattr(corrections, "_next_in_history", lambda _key: (instant, 1))
    request = recording(accessioner, case, recipient)

    def move_case():
        return move(supervisor, case, patient, other_patient)

    def record():
        return calls.record_call(**request)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if log_first:
                first = record()
                pid, attempt = submit(pool, move_case)
            else:
                first = move_case()
                pid, attempt = submit(pool, record)
            wait_for_block(pid, backend_pid(), attempt)
        if log_first:
            movement = attempt.result(timeout=WAIT)
            assert movement.recorded_at == first.recorded_at == instant
            assert first.patient_id == patient.pk and first.boundary_id is None
            assert call_history(accessioner, case.pk)[1][0]["earlier_scope"]
        else:
            with pytest.raises(ValidationError, match="out of date"):
                attempt.result(timeout=WAIT)
            assert not CallEntry.objects.exists() and not events().exists()
    assert Case.objects.get(pk=case.pk).patient_id == other_patient.pk
    assert not printable_calls(case.pk).entries
    new = calls.record_call(**recording(accessioner, case, recipient, message="Current record."))
    assert new.patient_id == other_patient.pk and new.boundary_id == CaseCorrection.objects.get().pk
    assert new.recorded_at == instant
    assert [row["message"] for row in printable_calls(case.pk).entries] == [new.message]


@pytest.mark.parametrize(
    "change", ["contact", "affiliation", "speaker", "recorder", "site", "cancel"]
)
def test_committing_directory_access_or_case_change_refuses_the_waiting_recorder(
    change, case, clinician, recipient, supervisor, accessioner, pathologist, clinic_site
):
    link = clinician.affiliations.get()
    choice = {"affiliation_id": link.pk, "contact_id": None} if change == "affiliation" else {}
    request = recording(accessioner, case, recipient, speaker_id=pathologist.pk, **choice)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "contact":
                update_contact(
                    actor=supervisor,
                    contact_id=recipient.pk,
                    expected_revision=1,
                    reason=REASON,
                    sites=[clinic_site],
                )
            elif change == "affiliation":
                affiliation(supervisor, link, False)
            elif change == "speaker":
                pathologist.groups.clear()
            elif change == "recorder":
                accessioner.groups.clear()
            elif change == "site":
                correct(supervisor, case, details={"site": clinic_site.pk})
            else:
                cancel(supervisor, case)
            pid, waiting = submit(pool, lambda: calls.record_call(**request))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied if change == "recorder" else ValidationError):
            waiting.result(timeout=WAIT)
    assert not CallEntry.objects.exists() and not events().exists()


def test_reassignment_takes_effect_for_a_waiting_pathologist(
    assigned, signer, supervisor, pathologist
):
    flag = calls.raise_finding(**raising(signer, assigned))
    pending = retracting(signer, flag)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assign_case(
                actor=supervisor,
                case_id=assigned.pk,
                pathologist=pathologist.pk,
                seen=flag.assignment_id,
                reason=REASON,
            )
            pid, waiting = submit(pool, lambda: calls.retract_finding(**pending))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied):
            waiting.result(timeout=WAIT)
    assert outstanding(pathologist, assigned) == {flag.pk}
    current = calls.retract_finding(**retracting(pathologist, flag))
    assert current.recorded_by_id == pathologist.pk and flag.recorded_by_id == signer.pk


@pytest.mark.usefixtures("synthetic_pdf")
def test_signing_invalidates_the_waiting_log_review(
    drafted, signer, accessioner, recipient, monkeypatch
):
    request = recording(accessioner, drafted, recipient)
    rendering, release = Event(), Event()
    render = services.render_pdf

    def pause(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    monkeypatch.setattr(services, "render_pdf", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        holder, signing = submit(pool, sign, signer, drafted)
        try:
            assert rendering.wait(timeout=WAIT)
            pid, logging = submit(pool, lambda: calls.record_call(**request))
            wait_for_block(pid, holder, logging)
        finally:
            release.set()
        issued = signing.result(timeout=WAIT)
        with pytest.raises(ValidationError, match="out of date"):
            logging.result(timeout=WAIT)
    assert not events().exists()
    saved = calls.record_call(**recording(accessioner, drafted, recipient))
    assert saved.latest_issue_id == issued.pk and saved.recorded_at >= issued.signed_at


def test_only_read_committed_can_append_even_through_raw_sql(case, accessioner, recipient):
    request = recording(accessioner, case, recipient)
    first = calls.record_call(**request)
    second = data(first, sequence=2, first_sequence=2)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            calls.record_call(**request)
        with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
            insert(second)
    assert list(CallEntry.objects.all()) == [first]
