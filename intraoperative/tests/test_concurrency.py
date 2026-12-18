"""Wait for real PostgreSQL conflicts, then recheck the committed facts."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from accounts.roles import SIGN_OUT_CAPABILITY
from cases.tests.test_correction_services import cancel, move
from cases.tests.test_correction_services import other_patient as other_patient
from catalog.models import CaseKind, CaseType
from catalog.tests.kinds import CASE_TYPE
from core.models import AuditEvent
from intraoperative import selectors, services
from intraoperative.models import Correlation, Entry, Kind, Outcome, Receipt, Result
from intraoperative.tests.factories import conversation, receipt, result
from intraoperative.tests.test_domain import REASON
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from signout.services import assign_case

pytestmark = pytest.mark.django_db(transaction=True)


def waiting(pool, operation):
    pid, future = submit(pool, operation)
    wait_for_block(pid, backend_pid(), future)
    return future


def receiving(actor, case):
    return partial(
        services.receive,
        actor=actor,
        case_id=case.pk,
        kind=Kind.GROSS,
        received_by_id=actor.pk,
        part_id=case.parts.first().pk,
        received_at=case.received_at,
        seen=selectors.review(actor, case.pk, "receive").seen,
    )


@pytest.mark.parametrize("commit", [True, False])
def test_duplicate_save_checks_the_winning_receipt_or_rollback(
    accessioner, supervisor, case, commit
):
    save = receiving(supervisor, case)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            receipt(accessioner, case)
            attempt = waiting(pool, save)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError, match="changed"):
                attempt.result(timeout=WAIT)
        else:
            assert attempt.result(timeout=WAIT).entry.number == 1
    assert Entry.objects.get().number == 1 and Receipt.objects.count() == 1
    assert AuditEvent.objects.filter(action="intraoperative.received").count() == 1


@pytest.mark.parametrize("change", ["call", "move", "cancel", "speaker"])
def test_report_rechecks_selected_communication_and_case_after_wait(
    drafted, signer, supervisor, patient, other_patient, pathologist, change
):
    saved = receipt(signer, drafted)
    selected = conversation(signer, drafted, speaker_id=pathologist.pk)
    record = partial(
        services.record_result,
        actor=signer,
        case_id=drafted.pk,
        entry_id=saved.entry_id,
        call_id=selected.pk,
        preliminary="Synthetic statement.",
        seen=selectors.review(signer, drafted.pk, "result", saved.entry_id).seen,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "call":
                conversation(
                    signer,
                    drafted,
                    supersedes_id=selected.pk,
                    reason=REASON,
                    read_back=True,
                    speaker_id=pathologist.pk,
                )
            elif change == "move":
                move(supervisor, drafted, patient, other_patient)
            elif change == "cancel":
                cancel(supervisor, drafted)
            else:
                pathologist.groups.clear()
            attempt = waiting(pool, record)
        with pytest.raises((PermissionDenied, ValidationError)):
            attempt.result(timeout=WAIT)
    assert not Result.objects.exists()
    assert not AuditEvent.objects.filter(action="intraoperative.reported").exists()


@pytest.mark.parametrize("change", ["assignment", "grant", "wording"])
def test_correlation_cannot_outlive_the_reviewed_state(
    drafted, signer, supervisor, pathologist, change
):
    saved = receipt(signer, drafted)
    reported = result(signer, saved)
    record = partial(
        services.correlate,
        actor=signer,
        case_id=drafted.pk,
        entry_id=saved.entry_id,
        outcome=Outcome.AGREEMENT,
        seen=selectors.review(signer, drafted.pk, "correlate", saved.entry_id).seen,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "assignment":
                for person in (pathologist, signer):
                    assign_case(
                        actor=supervisor,
                        case_id=drafted.pk,
                        seen=drafted.assignments.get(replaced_by=None).pk,
                        pathologist=person.pk,
                        reason=REASON,
                    )
            elif change == "grant":
                signer.user_permissions.remove(
                    signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY)
                )
            else:
                result(
                    signer,
                    saved,
                    call_id=reported.call_id,
                    reason=REASON,
                    preliminary="Changed synthetic statement.",
                )
            attempt = waiting(pool, record)
        with pytest.raises((PermissionDenied, ValidationError)):
            attempt.result(timeout=WAIT)
    assert not Correlation.objects.exists()


@pytest.mark.parametrize("direct", [False, True])
def test_first_receipt_prevents_concurrent_kind_change(
    case, surgical, accessioner, supervisor, direct
):
    change = (
        partial(CaseType.objects.filter(pk=surgical.pk).update, kind=CaseKind.CONSULTATION)
        if direct
        else partial(CASE_TYPE.change, supervisor, surgical, kind=CaseKind.CONSULTATION)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            receipt(accessioner, case)
            attempt = waiting(pool, change)
        with pytest.raises(IntegrityError if direct else ValidationError, match="intraoperative"):
            attempt.result(timeout=WAIT)
    assert CaseType.objects.get(pk=surgical.pk).kind == CaseKind.SURGICAL


def test_service_and_database_refuse_repeatable_read(case, accessioner):
    save = receiving(accessioner, case)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            save()
        with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
            Entry.objects.create(case=case, part=case.parts.first(), number=1)
    assert not Entry.objects.exists()
