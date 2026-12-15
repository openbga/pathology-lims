"""Consultation writes during ordinary account updates and concurrent role edits."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction

from accounts.models import User
from cases.models import Case
from cases.services import accession_receipt
from consultations import return_selectors, return_views, returns
from consultations.models import (
    ReceiptLine,
    ReceiptRevision,
    ReturnAction,
    ReturnBatch,
    ReturnLine,
    ReturnRevision,
    SourceRevision,
)
from consultations.services import correct_receipt, correct_source
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from labels.tests.test_concurrency import waiting
from reports.tests.test_review_round1_handoffs import WAIT
from reports.tests.test_review_round1_handoffs import submit as worker

from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside
from .test_corrections import receipt_details, source_details
from .test_return_pages import url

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


@pytest.mark.parametrize("action", ReturnAction.values)
@pytest.mark.parametrize("role", ["supervisor", "billing"], ids=["single", "multiple"])
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_role_edit_preserves_an_exact_retry(
    supervisor, mixed, outside, make_user, action, role, commit
):
    cancel(supervisor, mixed)
    group, _ = Group.objects.get_or_create(name=role)
    if role == "billing":
        supervisor.groups.add(group)
    if action == ReturnAction.RETURNED:
        write = partial(returns.record, **submit(supervisor, mixed, outside))
    else:
        handler = make_user("original-handler", "admin")
        returns.record(**submit(handler, mixed, outside))
        [batch] = return_selectors.options(supervisor, mixed.pk).batches
        common = dict(
            actor=supervisor, case_id=mixed.pk, batch_id=batch.pk, reason="Example mistake."
        )
        if action == ReturnAction.CORRECTED:
            write = partial(
                returns.correct,
                **common,
                token=batch.correct_token,
                returned_on=batch.current.returned_on,
                carrier="Corrected carrier",
            )
        else:
            write = partial(returns.void, **common, token=batch.void_token)

    before = return_selectors.options(supervisor, mixed.pk)
    audit_count = AuditEvent.objects.count()
    capability = supervisor.user_permissions.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            # Adding a capability holds the role row without closing the members' gates.
            Group.objects.select_for_update(no_key=True).get(pk=group.pk)
            group.permissions.add(capability)
            _, attempt = worker(pool, write)
            with pytest.raises(ValidationError, match="Try again"):
                attempt.result(timeout=WAIT)
            if not commit:
                transaction.set_rollback(True)
    assert group.permissions.filter(pk=capability.pk).exists() is commit
    assert AuditEvent.objects.count() == audit_count
    assert return_selectors.options(supervisor, mixed.pk).owed == before.owed
    assert ReturnRevision.objects.count() == len(before.batches)
    assert not CustodyEvent.objects.filter(action=Action.CORRECTED).exists()

    result = write()
    assert write() == result
    assert ReturnRevision.objects.get(action=action).actor == supervisor
    assert AuditEvent.objects.filter(action=returns.AUDIT[action], actor=supervisor).count() == 1
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3
    if action == ReturnAction.VOIDED:
        assert CustodyEvent.objects.filter(action=Action.CORRECTED, handler=handler).count() == 3


def test_new_role_during_return_preserves_the_form_and_rolls_back_custody(
    rf, supervisor, mixed, outside
):
    cancel(supervisor, mixed)
    args = submit(supervisor, mixed, outside)
    page = return_selectors.options(supervisor, mixed.pk)
    data = {name: value for name, value in args.items() if name not in ("actor", "case_id")}
    data.update(
        selection_token=page.token, confirmed="on", returned_on=args["returned_on"].isoformat()
    )
    request = rf.post(url("review", mixed), data)
    request.user = supervisor
    group, _ = Group.objects.get_or_create(name="billing")
    insert = ReturnLine.objects.bulk_create
    before = AuditEvent.objects.count()

    def add_role_before_lines(lines):
        # The return revision already passed its writer check. A membership
        # committed on a separate connection is visible to the line trigger.
        _, added = worker(pool, supervisor.groups.add, group)
        added.result(timeout=WAIT)
        return insert(lines)

    with ThreadPoolExecutor(max_workers=2) as pool, transaction.atomic():
        Group.objects.select_for_update(no_key=True).get(pk=group.pk)
        with patch.object(ReturnLine.objects, "bulk_create", side_effect=add_role_before_lines):
            _, attempt = worker(pool, return_views.review, request, mixed.pk)
            response = attempt.result(timeout=WAIT)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Try again" in html
    for field in ("token", "selection_token", "carrier", "returned_on"):
        assert data[field] in html
    assert supervisor.groups.filter(pk=group.pk).exists()
    assert AuditEvent.objects.count() == before
    assert not ReturnBatch.objects.exists() and not ReturnRevision.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()
    assert return_selectors.options(supervisor, mixed.pk).owed == page.owed
    assert returns.record(**args).lines.count() == 3


@pytest.mark.parametrize("void", [False, True], ids=["correct", "void"])
def test_role_edit_keeps_the_reason_on_the_change_form(
    rf, supervisor, mixed, outside, make_user, void
):
    cancel(supervisor, mixed)
    handler = make_user("original-handler", "admin")
    returns.record(**submit(handler, mixed, outside))
    [batch] = return_selectors.options(supervisor, mixed.pk).batches
    data = {
        "token": batch.void_token if void else batch.correct_token,
        "reason": "Correct the example entry.",
    }
    if not void:
        data.update(returned_on=batch.current.returned_on.isoformat(), carrier="Revised courier")
    request = rf.post(url("void" if void else "correct", mixed, batch), data)
    request.user = supervisor
    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        Group.objects.select_for_update(no_key=True).get(name="supervisor")
        post = partial(return_views.change, request, mixed.pk, batch.pk, void=void)
        _, attempt = worker(pool, post)
        response = attempt.result(timeout=WAIT)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Try again" in html and all(value in html for value in data.values())
    assert ReturnRevision.objects.get().actor == handler


def test_other_operational_errors_propagate(supervisor, mixed, outside):
    cancel(supervisor, mixed)
    args = submit(supervisor, mixed, outside)
    with (
        patch.object(ReturnRevision.objects, "create", side_effect=OperationalError("unrelated")),
        pytest.raises(OperationalError, match="unrelated"),
    ):
        returns.record(**args)
    assert not ReturnBatch.objects.exists()
