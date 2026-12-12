"""Committed outcomes on independent PostgreSQL connections, with observed lock waits."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import close_access
from attachments.models import Attachment
from attachments.services import withdraw_attachment
from cases import corrections
from cases.status import CANCELLED, status_of
from cases.tests.issued import cancel_case, move_evidence
from cases.tests.test_cancellation_and_files_take_turns import (
    backend_pid,
    other_connection,
    wait_for_blocked,
)
from histology.microtomy import prepare_from_part
from histology.models import Grossing, Slide
from patients.services import create_patient
from reports import services as reports
from reports.models import ReportVersion
from reports.tests.conftest import nothing_signed, seen_by, sign
from requisitions import services
from requisitions.models import Decision, Deficiency, RejectedPart
from signout.diagnosis import save_diagnosis
from signout.models import Diagnosis

from .helpers import authorizing, deciding, gross, oral, raised, raising, withdrawing

pytestmark = pytest.mark.django_db(transaction=True)


def waiting(worker, task):
    """Start a writer and confirm the caller's transaction blocks it before continuing."""
    pid = Queue()

    def run():
        pid.put(backend_pid())
        return task()

    future = worker.submit(other_connection, run)
    wait_for_blocked(pid.get(timeout=10))
    return future


def in_order(first, second, *, refusal=ValidationError):
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            first()
            future = waiting(worker, second)
        if refusal is None:
            return future.result(timeout=20)
        with pytest.raises(refusal) as error:
            future.result(timeout=20)
        return error.value


@pytest.mark.parametrize("hold_first", [True, False])
def test_hold_and_grossing(hold_first, case, parts, assistant, reason, accessioner):
    hold = partial(services.raise_deficiency, **raising(accessioner, case, reason, parts[0]))
    work = partial(gross, assistant, parts[0])
    if hold_first:
        assert in_order(hold, work).code == "held"
    else:
        # Late discovery still needs a hold. A rejection now requires material review.
        in_order(work, hold, refusal=None)
    assert Grossing.objects.exists() is not hold_first
    assert Deficiency.objects.get().holding


@pytest.mark.parametrize("hold_first", [True, False])
def test_hold_and_signing(hold_first, drafted, signer, accessioner, reason, monkeypatch, renderer):
    hold = partial(services.raise_deficiency, **raising(accessioner, drafted, reason))
    signing = partial(sign, signer, drafted, seen=seen_by(signer, drafted))
    if hold_first:
        assert in_order(hold, signing).code == "held"
        assert nothing_signed()
        return
    # Signing owns its durable transaction. Try to add a hold during its final render.
    render = reports.render_pdf
    futures = []
    with ThreadPoolExecutor(max_workers=1) as worker:

        def held(content):
            futures.append(waiting(worker, hold))
            return render(content)

        monkeypatch.setattr(reports, "render_pdf", held)
        signing()
        with pytest.raises(ValidationError):
            futures[0].result(timeout=20)
    assert ReportVersion.objects.count() == 1 and not Deficiency.objects.exists()


@pytest.mark.parametrize("reject_first", [True, False])
@pytest.mark.parametrize("work", ["slide", "draft"])
def test_rejection_and_new_work(
    assigned, parts, reason, accessioner, signer, histotechnologist, he, reject_first, work
):
    issue = raised(accessioner, assigned, reason, parts[0])
    reject = partial(
        services.decide, **deciding(accessioner, issue, "reject", reviewed_material=True)
    )
    if work == "slide":
        change = partial(
            prepare_from_part,
            actor=histotechnologist,
            case_id=assigned.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="touch",
            stain=he.pk,
        )
    else:
        change = partial(
            save_diagnosis,
            actor=signer,
            case_id=assigned.pk,
            parts=[parts[0].pk],
            text="Synthetic finding",
        )
    if reject_first:
        assert "rejected" in str(in_order(reject, change))
    else:
        assert in_order(change, reject).code == "changed"
    assert RejectedPart.objects.exists() is reject_first
    assert (Slide.objects.exists() or Diagnosis.objects.exists()) is not reject_first


@pytest.mark.parametrize("accept_first", [True, False])
def test_two_decisions(accept_first, case, parts, reason, accessioner, supervisor):
    issue = raised(accessioner, case, reason, parts[0])
    accept = partial(services.decide, **deciding(accessioner, issue))
    reject = partial(services.decide, **deciding(supervisor, issue, "reject"))
    first, second = (accept, reject) if accept_first else (reject, accept)
    assert services.NOT_OPEN in str(in_order(first, second))
    assert Decision.objects.get().outcome == ("accept" if accept_first else "reject")
    assert RejectedPart.objects.exists() is not accept_first


@pytest.mark.parametrize("move_first", [True, False])
def test_patient_move_and_terminal_rejection(
    move_first, case, reason, accessioner, supervisor, female
):
    issue = raised(accessioner, case, reason)
    reject = partial(services.decide, **deciding(accessioner, issue, "reject", cancel=True))
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    move = partial(
        corrections.move_case,
        actor=supervisor,
        case_id=case.pk,
        reason="Different record",
        shown=move_evidence(supervisor, case.pk, to=other.pk),
    )
    if move_first:
        assert in_order(move, reject).code == "changed"
    else:
        in_order(reject, move)
    case.refresh_from_db()
    assert (case.patient_id == other.pk) is move_first
    assert (status_of(accessioner, case) == CANCELLED) is not move_first
    assert Decision.objects.exists() is not move_first


@pytest.mark.parametrize("cancel_first", [True, False])
def test_authorization_and_cancellation(cancel_first, case, accessioner, supervisor):
    request = oral(accessioner, case)
    upload = partial(services.attach_authorization, **authorizing(accessioner, request))
    cancel = partial(cancel_case, actor=supervisor, case_id=case.pk, reason="Withdrawn")
    if cancel_first:
        in_order(cancel, upload)
    else:
        in_order(upload, cancel, refusal=None)
    assert status_of(supervisor, case) == CANCELLED
    assert Attachment.objects.exists() is not cancel_first


@pytest.mark.parametrize("revoke_first", [True, False])
def test_role_change_and_new_hold(revoke_first, case, accessioner, reason):
    hold = partial(services.raise_deficiency, **raising(accessioner, case, reason))

    @transaction.atomic
    def revoke():
        close_access([accessioner.pk])
        accessioner.groups.clear()

    if revoke_first:
        in_order(revoke, hold, refusal=PermissionDenied)
    else:
        in_order(hold, revoke, refusal=None)
    assert Deficiency.objects.exists() is not revoke_first


def test_two_supervisors_cannot_withdraw_from_the_same_reading(
    case, accessioner, supervisor, make_user
):
    other = make_user("other-supervisor", "supervisor", grant=True)
    request = oral(accessioner, case)
    upload = authorizing(accessioner, request)
    upload["files"] *= 2
    first, second = services.attach_authorization(**upload)
    one = partial(withdraw_attachment, **withdrawing(supervisor, request, first))
    two = partial(withdraw_attachment, **withdrawing(other, request, second))

    assert in_order(one, two).code == "changed"
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.withdrawn_by == supervisor and second.withdrawn_at is None
    withdraw_attachment(**withdrawing(other, request, second))
    second.refresh_from_db()
    assert second.withdrawn_by == other


def test_withdrawal_rechecks_the_patient_after_a_move_commits(
    case, accessioner, supervisor, female
):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    withdrawal = partial(withdraw_attachment, **withdrawing(supervisor, request, file))
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    move = partial(
        corrections.move_case,
        actor=supervisor,
        case_id=case.pk,
        reason="New record",
        shown=move_evidence(supervisor, case.pk, to=other.pk),
    )
    assert in_order(move, withdrawal).code == "changed"
    file.refresh_from_db()
    case.refresh_from_db()
    assert not file.is_withdrawn and case.patient_id == other.pk
