"""PostgreSQL lock conflicts on real marker edits and report issuance."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from catalog import services as setup
from core.models import AuditEvent, SignOff
from further_work import links
from further_work import services as work
from further_work.models import Order
from reports import amendments, content, selectors
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.further_addenda import issue, review, step
from reports.tests.test_amendment_release import opening
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_marker_issuance import REASON, REVISED, VALUES, completed, edit, record
from reports.tests.test_marker_issuance import choice as choice
from reports.tests.test_marker_issuance import followup as followup
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import stain as stain
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from reports.tests.test_review_round1_storage import archive
from signout import markers
from signout.models import MarkerResultRevision

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.fixture(params=["original", "addendum"])
def competing(request, ready, signer, viewer_signer, stain, histotechnologist):
    case, slide = ready
    if request.param == "original":
        selected = {"slide_id": slide.pk}
        record(signer, case, **selected, **VALUES)
        shown = selectors.preview_content(signer, case.pk)
        release = partial(sign, signer, case, seen=shown.seen)
    else:
        first = sign(signer, case)
        completion = completed(signer, histotechnologist, case, first, stain)
        selected = {"completion_id": completion.pk}
        record(signer, case, **selected, **VALUES)
        shown = review(viewer_signer, case, first, completion.pk)
        release = partial(issue, viewer_signer, case, first, completion.pk, seen=shown.seen)
    return release, edit(signer, case, **selected)


@pytest.mark.parametrize("action", ["edit", "withdraw", "rollback"])
def test_waiting_signer_rechecks_the_committed_revision(competing, action, viewer_signer):
    release, selected = competing
    before = archive(ReportVersion, ReportFile, SignOff)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if action == "edit":
                markers.save_result(**selected, reason=REASON, narrative=REVISED)
            else:
                markers.withdraw_result(**selected, reason=REASON)
            worker, attempt = submit(pool, release)
            wait_for_block(worker, backend_pid(), attempt)
            if action == "rollback":
                transaction.set_rollback(True)
        if action == "rollback":
            version = attempt.result(timeout=WAIT)
            body = selectors.version_content(viewer_signer, version.number)
            assert body.get("addition", body)["markers"][0]["narrative"] == VALUES["narrative"]
            assert MarkerResultRevision.objects.count() == 1
        else:
            with pytest.raises(ValidationError) as exc:
                attempt.result(timeout=WAIT)
            assert exc.value.code == "changed"
            assert archive(*before) == before


@pytest.mark.parametrize("change", ["edit", "withdraw"])
def test_issue_closes_a_waiting_edit_without_losing_the_reviewed_result(
    competing, change, viewer_signer, monkeypatch
):
    release, selected = competing
    if change == "edit":
        other = partial(markers.save_result, **selected, reason=REASON, narrative=REVISED)
    else:
        other = partial(markers.withdraw_result, **selected, reason=REASON)
    issued = _release_first(monkeypatch, release, other)
    body = selectors.version_content(viewer_signer, issued.number)
    assert body.get("addition", body)["markers"][0]["narrative"] == VALUES["narrative"]
    assert MarkerResultRevision.objects.count() == 1
    assert not AuditEvent.objects.filter(action__in=["marker.changed", "marker.withdrawn"]).exists()


def test_direct_issuance_waits_for_result_writers_and_rechecks_the_document(ready, signer):
    case, slide = ready
    record(signer, case, slide_id=slide.pk, **VALUES)
    body = content.build(case.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            void = markers.withdraw_result(**edit(signer, case, slide_id=slide.pk), reason=REASON)

            def issue_prior():
                with transaction.atomic():
                    key, _ = insert_version(case, signer, at=void.recorded_at, document=body)
                    insert_file(key)

            worker, attempt = submit(pool, issue_prior)
            wait_for_block(worker, backend_pid(), attempt)
        with pytest.raises(IntegrityError) as refused:
            attempt.result(timeout=WAIT)
    assert refused.value.__cause__.diag.constraint_name == "reports_reportversion_markers"
    assert not ReportVersion.objects.exists() and not SignOff.objects.exists()


@pytest.mark.parametrize("action", ["invalidate", "replace"])
def test_reviewed_result_stays_with_its_completion_and_current_target(
    followup, signer, viewer_signer, action, monkeypatch
):
    case, target, selected = followup
    item = record(signer, case, completion_id=selected.pk, **VALUES)
    shown = review(viewer_signer, case, target, selected.pk)
    sign_review = partial(issue, viewer_signer, case, target, selected.pk, seen=shown.seen)
    if action == "invalidate":
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                order = Order.objects.get(pk=selected.order_id)
                work.invalidate(**step(signer, order, "invalidate"), reason=REASON)
                worker, attempt = submit(pool, sign_review)
                wait_for_block(worker, backend_pid(), attempt)
            with pytest.raises(ValidationError) as refused:
                attempt.result(timeout=WAIT)
        assert refused.value.code == "changed"
        assert links.for_addendum(signer, case.pk, selected.pk) is None
        assert not ReportVersion.objects.filter(further_completion_id=selected.pk).exists()
        with pytest.raises(ValidationError):
            review(viewer_signer, case, target, selected.pk)
    else:
        replacement = _release_first(
            monkeypatch, partial(amendment, signer, case, target), sign_review
        )
        current = review(viewer_signer, case, replacement, selected.pk)
        assert current.markers == shown.markers and current.seen != shown.seen
        issued = issue(viewer_signer, case, replacement, selected.pk, seen=current.seen)
        body = selectors.version_content(viewer_signer, issued.number)
        assert body["addition"]["markers"] == shown.markers
    assert MarkerResultRevision.objects.get().pk == item.pk


def test_a_new_amendment_choice_is_current_after_any_wait(ready, signer, supervisor, choice):
    case, slide = ready
    result = record(signer, case, slide_id=slide.pk, **VALUES)
    first = sign(signer, case)
    amendments.open_amendment(**opening(signer, case, first))
    field = f"marker:{result.output}:choice"
    save = partial(saved, signer, case, first, values=[(field, str(choice.pk))])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            setup.update_marker_choice(
                actor=supervisor,
                choice_id=choice.choice_id,
                expected_revision=1,
                reason=REASON,
                is_active=False,
            )
            worker, attempt = submit(pool, save)
            wait_for_block(worker, backend_pid(), attempt)
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
    assert field in refused.value.message_dict
    assert AmendmentRevision.objects.count() == 1
