"""The slide-rejection race in each order (review round 2, SO16: the reviewer's sign-first schedule
of the shipped race test, adopted; the other findings of its module wait for PR #19's replay)."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError

from cases.status import status_of
from reports.tests import test_concurrency as concurrency
from reports.tests.conftest import *  # noqa: F403 - the ordinary release fixtures
from reports.tests.test_review_round1_handoffs import submit, wait_for_block

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]
held_render = concurrency.held_render


@pytest.mark.django_db(transaction=True)
def test_shipped_race_expectation_accepts_sign_first_with_a_pending_rejection(
    slide_case, signer, histotechnologist, held_render, monkeypatch
):
    """Drive the branch's existing two-worker test into the sign-first order it permits."""
    case, slide = slide_case
    rendering, release = held_render

    def sign_first(jobs):
        sign_job, reject_job = jobs
        with ThreadPoolExecutor(max_workers=2) as workers:
            signer_pid, signature = submit(workers, sign_job)
            try:
                assert rendering.wait(timeout=concurrency.WAIT)
                technician_pid, rejection = submit(workers, reject_job)
                wait_for_block(technician_pid, signer_pid, rejection)
            finally:
                release.set()
            version = signature.result(timeout=concurrency.WAIT)
            with pytest.raises(ValidationError) as refusal:
                rejection.result(timeout=concurrency.WAIT)
        assert refusal.value.code == "closed"
        assert status_of(histotechnologist, case) == "signed_out"
        slide.refresh_from_db()
        assert slide.rejected_at is None
        return [("ok", version), ("refused", refusal.value)]

    monkeypatch.setattr(concurrency, "race", sign_first)
    concurrency.test_signing_racing_a_slide_rejection(0, slide_case, signer, histotechnologist)


@pytest.mark.django_db(transaction=True)
def test_shipped_race_expectation_accepts_reject_first(
    slide_case, signer, histotechnologist, monkeypatch
):
    """The other order, forced: the rejection commits first and the signature reads the case back
    in histology."""

    def reject_first(jobs):
        sign_job, reject_job = jobs
        results = {}
        for name, job in (("reject", reject_job), ("sign", sign_job)):
            try:
                results[name] = ("ok", job())
            except (ValidationError, concurrency.PermissionDenied) as exc:
                results[name] = ("refused", exc)
        return [results["sign"], results["reject"]]

    monkeypatch.setattr(concurrency, "race", reject_first)
    concurrency.test_signing_racing_a_slide_rejection(0, slide_case, signer, histotechnologist)
