"""Under real lock waits the saved decision must still match the reviewer's reading."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from cytology.correlation import record_review
from cytology.correlation_selectors import review
from cytology.models import CorrelationReview
from histology.tests.conftest import he as he
from reports import services
from reports.models import AmendmentDraft
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import grant_sign_out
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .correlation_helpers import correlation_cases as correlation_cases
from .test_correlation import form, significant
from .test_correlation import pair as pair
from .test_rescreen_concurrency import competing

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["grant", "merge", "draft", "review", "correction"])
def test_waiting_reviewer_rechecks_the_authority_family_drafts_and_review_head(
    signer, pair, supervisor, patient, duplicate, change
):
    left, right = pair
    data = form(signer, pair)
    failure = ValidationError
    if change == "grant":
        first = signer.user_permissions.clear
        failure = PermissionDenied
    elif change == "merge":
        first = partial(merge, supervisor, duplicate, patient)
    elif change == "draft":
        first = partial(saved, signer, right.report.case, right)
        data = significant(signer, pair)
    elif change == "review":
        first = partial(record_review, **data)
    else:
        record_review(**data)
        data = form(signer, pair, outcome="unrelated", cause="Example.", reason="Reconsidered.")
        first = partial(record_review, **data)
    refusal = competing(first, partial(record_review, **data), failure=failure)
    if failure is ValidationError:
        assert refusal.code == "stale"
    assert CorrelationReview.objects.count() == {"review": 1, "correction": 2}.get(change, 0)
    if change == "draft":
        assert AmendmentDraft.objects.get().target == right
    if change == "merge":
        assert review(signer, left.pk, right.pk).evidence != data["evidence"]


def test_waiting_review_cannot_open_a_draft_on_a_replaced_source(
    signer, pair, monkeypatch, make_user
):
    current, peer = pair
    data = significant(signer, pair)
    colleague = grant_sign_out(make_user("editing-colleague", "pathologist"))
    original = services._write
    pending = []

    with ThreadPoolExecutor(max_workers=1) as pool:

        def after_issue(*args, **kwargs):
            issued = original(*args, **kwargs)
            pid, waiting = submit(pool, partial(record_review, **data))
            wait_for_block(pid, backend_pid(), waiting)
            pending.append(waiting)
            return issued

        # Hold the real issuing transaction immediately before it commits.
        monkeypatch.setattr(services, "_write", after_issue)
        replacement = amendment(colleague, peer.report.case, peer)
        with pytest.raises(ValidationError) as refusal:
            pending[0].result(timeout=WAIT)
    assert refusal.value.code == "stale"
    assert not CorrelationReview.objects.exists()
    assert AmendmentDraft.objects.count() == 1
    assert review(signer, current.pk, peer.pk).peer.source.pk == replacement.pk


def test_review_refuses_a_snapshot_that_cannot_see_commits_after_waits(signer, pair):
    data = form(signer, pair)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            record_review(**data)
    assert not CorrelationReview.objects.exists()
