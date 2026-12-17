"""Use distinct connections and wait for the actual PostgreSQL lock conflict."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from cases.status import status_of
from core.models import AuditEvent, SignOff
from further_work import services as work
from further_work import status
from further_work.models import Event as WorkEvent
from further_work.models import EventKind, Order
from histology.status import READY_FOR_REVIEW
from reports import services
from reports.models import ReportFile, ReportVersion
from reports.selectors import preview_content
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import seen_by, sign
from reports.tests.further_addenda import complete, issue, request_for, review, step
from reports.tests.test_database import insert_version
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def _release_first(monkeypatch, first, other, *, raw=False):
    """Pause a real release after its final review under lock, before any insert."""
    rendering, release = Event(), Event()
    render = services.render_pdf

    def held(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    monkeypatch.setattr(services, "render_pdf", held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner, writing = submit(pool, first)
        try:
            assert rendering.wait(timeout=WAIT)
            pid, waiting = submit(pool, other)
            wait_for_block(pid, owner, waiting)
        finally:
            release.set()
        made = writing.result(timeout=WAIT)
        if raw:
            with pytest.raises(IntegrityError, match="issued further-work order"):
                waiting.result(timeout=WAIT)
        else:
            with pytest.raises(ValidationError):
                waiting.result(timeout=WAIT)
        return made


@pytest.mark.parametrize("cancel", [False, True])
def test_a_waiting_original_needs_fresh_review_even_after_cancellation(signer, slide_case, cancel):
    case, _ = slide_case
    before = seen_by(signer, case)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            order = work.place(**request_for(signer, case))
            if cancel:
                work.cancel(**step(signer, order, "cancel"), reason="Synthetic cancellation.")
            pid, waiting = submit(pool, sign_claim, signer, case, before)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as refused:
            waiting.result(timeout=WAIT)
    assert refused.value.code == ("changed" if cancel else "not_ready")
    assert not ReportVersion.objects.exists() and not SignOff.objects.exists()
    if not cancel:
        assert status_of(signer, case) == status.FURTHER_WORK
        assert "Further work is open" in " ".join(preview_content(signer, case.pk).blockers)
        with pytest.raises(IntegrityError, match="Resolve outstanding"), transaction.atomic():
            insert_version(case, signer)
        work.cancel(**step(signer, order, "cancel"), reason="Synthetic cancellation.")
    assert status_of(signer, case) == READY_FOR_REVIEW
    assert sign(signer, case).sequence == 1


def test_waiting_unsigned_order_never_becomes_a_signed_case_order(signer, slide_case, monkeypatch):
    case, _ = slide_case
    request = request_for(signer, case)
    made = _release_first(monkeypatch, partial(sign, signer, case), partial(work.place, **request))
    assert made.sequence == 1
    assert not Order.objects.exists()


@pytest.mark.parametrize("action", ["withdraw", "withdraw and cancel", "roll back"])
def test_waiting_signature_reads_committed_completion(
    signer, viewer_signer, histotechnologist, slide_case, action
):
    case, _ = slide_case
    first = sign(signer, case)
    completion = complete(signer, histotechnologist, case, first)
    order = Order.objects.get(pk=completion.order_id)
    token = review(viewer_signer, case, first, completion.pk).seen
    signing = partial(issue, viewer_signer, case, first, completion.pk, seen=token)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            work.invalidate(**step(signer, order, "invalidate"), reason="Synthetic withdrawal.")
            if action == "withdraw and cancel":
                work.cancel(**step(signer, order, "cancel"), reason="Synthetic cancellation.")
            pid, waiting = submit(pool, signing)
            wait_for_block(pid, backend_pid(), waiting)
            if action == "roll back":
                transaction.set_rollback(True)
        if action == "roll back":
            made = waiting.result(timeout=WAIT)
            assert ReportVersion.objects.get(pk=made.pk).further_completion_id == completion.pk
        else:
            with pytest.raises(ValidationError) as refused:
                waiting.result(timeout=WAIT)
            assert refused.value.code == "changed"
            assert ReportVersion.objects.count() == SignOff.objects.count() == 1
            assert not AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()


@pytest.mark.parametrize("competing", ["sign", "withdraw", "raw withdrawal", "amend first"])
def test_issuance_serializes_with_a_second_signature_withdrawal_or_replacement(
    signer, viewer_signer, histotechnologist, slide_case, monkeypatch, competing
):
    case, _ = slide_case
    first = sign(signer, case)
    selected = complete(signer, histotechnologist, case, first)
    order = Order.objects.get(pk=selected.order_id)

    def signing(actor):
        seen = review(actor, case, first, selected.pk).seen
        return partial(issue, actor, case, first, selected.pk, seen=seen)

    release = signing(signer)
    if competing == "sign":
        other = signing(viewer_signer)
    elif competing == "withdraw":
        other = partial(
            work.invalidate,
            **step(viewer_signer, order, "invalidate"),
            reason="Synthetic withdrawal.",
        )
    elif competing == "raw withdrawal":
        last = WorkEvent.objects.get(pk=selected.pk)
        other = partial(
            WorkEvent.objects.create,
            order_id=order.pk,
            sequence=last.sequence + 1,
            actor_id=viewer_signer.pk,
            patient_id=last.patient_id,
            output_number=last.output_number,
            kind=EventKind.INVALIDATED,
            reason="Synthetic withdrawal.",
        )
    else:
        other = release
        release = partial(amendment, viewer_signer, case, first)
    made = _release_first(monkeypatch, release, other, raw=competing == "raw withdrawal")
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 2
    )
    assert not WorkEvent.objects.filter(kind=EventKind.INVALIDATED).exists()
    if competing == "amend first":
        assert status.awaiting().get().completion_id == selected.pk
        assert issue(signer, case, made, selected.pk).sequence == 3
    else:
        assert ReportVersion.objects.get(pk=made.pk).further_completion_id == selected.pk
        assert not status.awaiting().exists()
    assert AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).count() == 1
