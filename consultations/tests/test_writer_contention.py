"""An ordinary update of the writer's row must finish before consultation work starts."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied
from django.db import transaction

from accounts.models import User
from cases.models import Case
from cases.services import accession_receipt
from consultations import return_selectors, returns
from consultations.models import ReceiptLine, ReceiptRevision, ReturnAction, SourceRevision
from consultations.services import correct_receipt, correct_source
from custody.models import Action, CustodyEvent
from labels.tests.test_concurrency import waiting

from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside
from .test_corrections import receipt_details, source_details

pytestmark = pytest.mark.django_db(transaction=True)


def during_update(write, *, actor, **values):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            User.objects.select_for_update(no_key=True).get(pk=actor.pk)
            User.objects.filter(pk=actor.pk).update(first_name="Example")
            attempt = waiting(pool, write, actor=actor, **values)
            # The writer must still be waiting on its account before taking the case.
            if "case_id" in values:
                Case.objects.select_for_update(nowait=True).get(pk=values["case_id"])
        return attempt.result(timeout=20)


def test_intake_waits_for_writer_update(accessioner, supervisor, consultation_args):
    args = consultation_args(received_by=supervisor)
    case, created = during_update(accession_receipt, actor=accessioner, **args)
    assert created and accession_receipt(actor=accessioner, **args) == (case, False)
    assert SourceRevision.objects.get().actor == accessioner
    assert ReceiptLine.objects.get().received_by == supervisor


@pytest.mark.parametrize(
    "write, details, history",
    [
        (correct_source, source_details, SourceRevision),
        (correct_receipt, receipt_details, ReceiptRevision),
    ],
)
def test_intake_correction_waits_for_writer_update(
    accessioner, viewer_accessioner, consultation_args, write, details, history
):
    receipt, _ = accession_receipt(actor=accessioner, **consultation_args())
    case = Case.objects.get(pk=receipt.pk)
    change = during_update(write, **details(viewer_accessioner, case))
    assert history.objects.get(sequence=2) == change
    assert change.actor == viewer_accessioner and change.previous == history.objects.get(sequence=1)


@pytest.mark.parametrize("commit", [True, False], ids=["revoked", "rolled-back"])
def test_receipt_correction_rechecks_the_grant_after_waiting(
    accessioner, viewer_accessioner, consultation_args, commit
):
    receipt, _ = accession_receipt(actor=accessioner, **consultation_args())
    args = receipt_details(viewer_accessioner, Case.objects.get(pk=receipt.pk))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            viewer_accessioner.user_permissions.clear()
            attempt = waiting(pool, correct_receipt, **args)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(PermissionDenied):
                attempt.result(timeout=20)
            assert ReceiptRevision.objects.get().sequence == 1
        else:
            assert attempt.result(timeout=20).sequence == 2


@pytest.mark.parametrize("action", ReturnAction.values)
def test_return_waits_for_writer_update(supervisor, mixed, outside, make_user, action):
    cancel(supervisor, mixed)
    if action == ReturnAction.RETURNED:
        batch = during_update(returns.record, **submit(supervisor, mixed, outside))
        revision = batch.revisions.get()
    else:
        handler = make_user("original-handler", "supervisor")
        returns.record(**submit(handler, mixed, outside))
        [batch] = return_selectors.options(supervisor, mixed.pk).batches
        args = dict(
            actor=supervisor, case_id=mixed.pk, batch_id=batch.pk, reason="Example mistake."
        )
        if action == ReturnAction.CORRECTED:
            revision = during_update(
                returns.correct,
                **args,
                token=batch.correct_token,
                returned_on=batch.current.returned_on,
                carrier="Corrected carrier",
            )
        else:
            revision = during_update(returns.void, **args, token=batch.void_token)
            assert (
                CustodyEvent.objects.filter(action=Action.CORRECTED, handler=handler).count() == 3
            )
    assert revision.action == action and revision.actor == supervisor
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3
    assert return_selectors.owed(supervisor, mixed.pk).count() == (
        3 if action == ReturnAction.VOIDED else 0
    )
