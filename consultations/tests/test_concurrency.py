"""A concurrent change must be visible after the writer waits for its lock."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from accounts.acting import close_access
from accounts.models import User
from cases.models import Case, CaseNumberCounter
from cases.services import accession_receipt
from catalog.models import CaseKind, CaseType
from catalog.tests.kinds import CASE_TYPE
from clients.models import ClinicianAffiliation
from consultations.models import Consultation, ReceiptLine, ReceiptRevision, SourceRevision
from consultations.services import correct_receipt, correct_source
from core.models import AuditEvent
from custody.models import CustodyEvent
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .arrivals import consultation_args as consultation_args
from .test_corrections import receipt_details, source_details

pytestmark = pytest.mark.django_db(transaction=True)


def waiting(pool, call):
    pid, result = submit(pool, call)
    wait_for_block(pid, backend_pid(), result)
    return result


@pytest.mark.parametrize("commit", [True, False])
def test_retry_waits_for_the_complete_arrival(accessioner, consultation_args, commit):
    receive = partial(accession_receipt, actor=accessioner, **consultation_args())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first, created = receive()
            assert created
            second = waiting(pool, receive)
            if not commit:
                transaction.set_rollback(True)
        saved, fresh = second.result(timeout=WAIT)
    assert fresh is (not commit) and (first.pk == saved.pk) is commit
    assert first.number == saved.number and CaseNumberCounter.objects.get().last == 1
    assert Consultation.objects.get().pk == saved.pk and Case.objects.get().pk == saved.pk
    assert ReceiptLine.objects.count() == ReceiptRevision.objects.count() == 1
    assert SourceRevision.objects.count() == CustodyEvent.objects.count() == 1
    assert AuditEvent.objects.filter(action="case.accessioned").count() == 1


@pytest.mark.parametrize("direct", [False, True], ids=["catalog", "database"])
def test_kind_edit_waits_for_first_outside_material(
    accessioner, consultation_args, supervisor, consultation_type, direct
):
    change = (
        partial(CaseType.objects.filter(pk=consultation_type.pk).update, kind=CaseKind.SURGICAL)
        if direct
        else partial(CASE_TYPE.change, supervisor, consultation_type, kind=CaseKind.SURGICAL)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            receipt, _ = accession_receipt(actor=accessioner, **consultation_args())
            attempt = waiting(pool, change)
        with pytest.raises(IntegrityError if direct else ValidationError, match="outside material"):
            attempt.result(timeout=WAIT)
    assert Consultation.objects.get().pk == receipt.pk
    consultation_type.refresh_from_db()
    assert consultation_type.kind == CaseKind.CONSULTATION


@pytest.mark.parametrize("subject", ["actor", "link", "location", "type"])
def test_recheck_after_a_change_already_in_progress(
    accessioner, consultation_args, supervisor, receiving_location, subject
):
    args = consultation_args()
    receive = partial(accession_receipt, actor=accessioner, **args)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if subject == "actor":
                close_access([accessioner.pk])
                User.objects.filter(pk=accessioner.pk).update(is_active=False)
            elif subject == "link":
                link = args["consultation"]["party"]["affiliation_id"]
                ClinicianAffiliation.objects.filter(pk=link).update(revision=2, is_active=False)
            elif subject == "location":
                receiving_location.revision += 1
                receiving_location.name = "Changed name"
                receiving_location.save()
            else:
                CASE_TYPE.change(supervisor, args["case_type"], kind=CaseKind.SURGICAL)
            attempt = waiting(pool, receive)
        with pytest.raises(PermissionDenied if subject == "actor" else ValidationError):
            attempt.result(timeout=WAIT)
    assert not CaseNumberCounter.objects.exists() and not Case.objects.exists()
    assert not CustodyEvent.objects.exists() and not Consultation.objects.exists()


@pytest.mark.parametrize("first_source", [True, False], ids=["source", "receipt"])
def test_competing_corrections_cannot_overwrite_the_reviewed_record(
    accessioner, consultation_args, viewer_accessioner, first_source
):
    receipt, _ = accession_receipt(actor=accessioner, **consultation_args())
    case = Case.objects.get(pk=receipt.pk)
    source = partial(correct_source, **source_details(accessioner, case))
    item = partial(correct_receipt, **receipt_details(viewer_accessioner, case))
    first, second = (source, item) if first_source else (item, source)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first()
            attempt = waiting(pool, second)
        with pytest.raises(ValidationError, match="consultation changed"):
            attempt.result(timeout=WAIT)
    assert SourceRevision.objects.count() == (2 if first_source else 1)
    assert ReceiptRevision.objects.count() == (1 if first_source else 2)
