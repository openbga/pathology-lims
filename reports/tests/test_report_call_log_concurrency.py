"""Printed conversations and placement stay consistent from review through issuance."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import SignOff
from reports import call_selectors, calls, content, selectors, services
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording, voiding
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_report_call_log import AFTER, BEFORE, KINDS, OFF, proposal
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from reports.tests.test_review_round1_storage import archive

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("change", ["profile", "call"])
def test_the_waiting_signer_rechecks_the_committed_placement_and_case_history(
    kind, change, signer, drafted, accessioner, recipient, viewer_signer, place
):
    place(AFTER)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    preview, issue = proposal(kind, signer, drafted)
    seen = preview().seen
    before = archive(ReportVersion, ReportFile, SignOff)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "profile":
                place(BEFORE)
            else:
                calls.void_call(**voiding(accessioner, call))
            pid, attempt = submit(pool, issue, seen)
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
    assert refused.value.code == "changed" and archive(*before) == before
    accepted = issue(preview().seen)
    body = selectors.version_content(viewer_signer, accepted.number)
    if change == "profile":
        assert body["call_log"]["placement"] == BEFORE
    else:
        assert "call_log" not in body


@pytest.mark.parametrize("kind", KINDS)
def test_recording_between_head_and_entries_does_not_mix_two_readings(
    kind, signer, drafted, accessioner, recipient, place, monkeypatch
):
    place(AFTER)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    preview, issue = proposal(kind, signer, drafted)
    old = preview()
    waiting = voiding(accessioner, call)
    reader = current_thread()
    head = call_selectors._head

    def interleave(case_id):
        result = head(case_id)
        if current_thread() is reader:
            with ThreadPoolExecutor(max_workers=1) as pool:
                _, void = submit(pool, lambda: calls.void_call(**waiting))
                void.result(timeout=WAIT)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(call_selectors, "_head", interleave)
        assert preview() == old
    assert preview().seen != old.seen
    with pytest.raises(ValidationError) as exc:
        issue(old.seen)
    assert exc.value.code == "changed"


def test_a_new_print_setting_waits_until_the_current_document_has_been_issued(
    signer, drafted, viewer_signer, accessioner, recipient, place, monkeypatch
):
    place(AFTER)
    calls.record_call(**recording(accessioner, drafted, recipient))
    rendering, release = Event(), Event()
    render = services.render_pdf

    def pause(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    with ThreadPoolExecutor(max_workers=2) as pool, monkeypatch.context() as patch:
        patch.setattr(services, "render_pdf", pause)
        holder, signing = submit(pool, sign, signer, drafted)
        try:
            assert rendering.wait(timeout=WAIT)
            pid, other = submit(pool, place, BEFORE)
            wait_for_block(pid, holder, other)
        finally:
            release.set()
        first = signing.result(timeout=WAIT)
        other.result(timeout=WAIT)
    second = addendum(signer, drafted, first)
    for issue, expected in ((first, AFTER), (second, BEFORE)):
        assert (
            selectors.version_content(viewer_signer, issue.number)["call_log"]["placement"]
            == expected
        )


@pytest.mark.parametrize("change", ["profile", "call", "unprinted call"])
def test_direct_writers_also_wait_and_recheck_before_issuing(
    change, drafted, signer, accessioner, recipient, place
):
    place(AFTER)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    if change == "unprinted call":
        place(OFF)
    prior = content.build(drafted.pk)

    def raw():
        with transaction.atomic():
            # With printing off the document still matches, but the void
            # committed while we waited is newer than this signature.
            at = call.recorded_at if change == "unprinted call" else timezone.now()
            key, _ = insert_version(drafted, signer, at=at, document=prior)
            insert_file(key)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "profile":
                place(BEFORE)
            else:
                calls.void_call(**voiding(accessioner, call))
            pid, attempt = submit(pool, raw)
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(IntegrityError) as exc:
            attempt.result(timeout=WAIT)
    assert exc.value.__cause__.diag.constraint_name == "reports_reportversion_log_agrees"
    assert not ReportVersion.objects.exists() and not SignOff.objects.exists()
