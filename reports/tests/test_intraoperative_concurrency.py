"""Check real account, directory and case lock waits in the release transactions."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from clients.clinicians import update_affiliation
from intraoperative import selectors, services
from intraoperative.models import Correlation, Receipt
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import amendments, calls, content
from reports.models import AmendmentRevision, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import seen_by, sign
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_call_history import voiding
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_intraoperative_amendments import CALL, OUTCOME
from reports.tests.test_intraoperative_database import GUARD
from reports.tests.test_intraoperative_release import REASON, no_issue, void
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.parametrize("change", ["call", "role", "new entry", "restored", "raw", "rollback"])
def test_waiting_original_rechecks_committed_evidence(drafted, signer, change):
    row = receipt(signer, drafted)
    report = result(signer, row)
    correlation(signer, report)
    claim = seen_by(signer, drafted)
    prior = content.build(drafted.pk)

    def raw():
        with transaction.atomic():
            key, _ = insert_version(drafted, signer, at=timezone.now(), document=prior)
            insert_file(key)

    attempt = raw if change == "raw" else partial(sign_claim, signer, drafted, claim)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "call":
                calls.void_call(**voiding(signer, report.call))
            elif change == "role":
                signer.groups.clear()
            elif change == "new entry":
                void(signer, receipt(signer, drafted))
            else:
                correlation(signer, report, reason=REASON, outcome="major")
                if change == "restored":
                    correlation(signer, report, reason=REASON)
            pid, waiting = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), waiting)
            if change == "rollback":
                transaction.set_rollback(True)
        if change == "rollback":
            issued = waiting.result(timeout=WAIT)
            assert ReportVersion.objects.get().pk == issued.pk
            assert Correlation.objects.count() == 1
            return
        if change == "raw":
            with pytest.raises(IntegrityError) as refusal:
                waiting.result(timeout=WAIT)
            assert refusal.value.__cause__.diag.constraint_name == GUARD
        else:
            with pytest.raises(PermissionDenied if change == "role" else ValidationError):
                waiting.result(timeout=WAIT)
    no_issue()


def test_original_issued_first_closes_a_waiting_void(signer, drafted, monkeypatch):
    row = receipt(signer, drafted)
    correlation(signer, result(signer, row))
    claim = selectors.review(signer, drafted.pk, "void", row.entry_id)
    cancel = partial(
        services.void,
        actor=signer,
        case_id=drafted.pk,
        entry_id=row.entry_id,
        seen=claim.seen,
        reason=REASON,
    )
    issued = _release_first(monkeypatch, partial(sign, signer, drafted), cancel)
    assert ReportVersion.objects.get().pk == issued.pk
    assert Receipt.objects.get() == row


@pytest.mark.parametrize("stage", ["save", "issue"])
@pytest.mark.parametrize("change", ["author", "speaker", "affiliation", "superseded"])
def test_selected_conversation_waits_for_role_directory_and_case_changes(
    drafted, signer, viewer_signer, supervisor, make_user, stage, change
):
    correlation(signer, result(signer, receipt(signer, drafted)))
    target = sign(signer, drafted)
    speaker = make_user("example-speaker", "pathologist")
    call = conversation(signer, drafted, speaker_id=speaker.pk)
    values = [(CALL, str(call.sequence)), (OUTCOME, "agreement")]
    if stage == "save":
        options = opening(viewer_signer, drafted, target)
        amendments.open_amendment(**options)
        attempt = partial(
            amendments.save_amendment,
            **options,
            source_id=target.pk,
            expected_revision=1,
            values=values,
        )
    else:
        saved(viewer_signer, drafted, target, values=values)
        shown = review(viewer_signer, drafted, target)
        attempt = partial(amendment, viewer_signer, drafted, target, seen=shown.seen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "author":
                viewer_signer.groups.clear()
            elif change == "speaker":
                speaker.groups.clear()
            elif change == "affiliation":
                update_affiliation(
                    actor=supervisor,
                    affiliation_id=call.affiliation_id,
                    expected_revision=call.affiliation.revision,
                    is_active=False,
                    reason=REASON,
                )
            else:
                calls.void_call(**voiding(signer, call))
            pid, waiting = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied if change == "author" else ValidationError):
            waiting.result(timeout=WAIT)
    assert ReportVersion.objects.count() == 1
    assert AmendmentRevision.objects.count() == (1 if stage == "save" else 2)
