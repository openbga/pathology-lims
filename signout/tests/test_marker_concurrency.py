"""Real PostgreSQL connections compete to record, withdraw and invalidate results."""

from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from attachments.services import withdraw_attachment
from catalog.selectors import current_marker_choice
from catalog.services import update_marker_choice
from core.models import AuditEvent
from further_work.tests.test_domain_followup import change
from histology.services import add_photographs
from histology.tests.test_services import photo
from histology.tests.test_staining_services import done, reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.test_concurrency import race, reassigning
from signout import markers
from signout.marker_selectors import editor
from signout.models import MarkerResultRevision
from signout.tests.test_review_diagnosis_round1_handoffs import commit_in_order

from .test_marker_completions import completed as completed
from .test_marker_results import checked as checked
from .test_marker_results import choice as choice
from .test_marker_results import claim, frozen, more
from .test_marker_results import marker as marker

pytestmark = pytest.mark.django_db(transaction=True)


def test_two_submissions_and_two_corrections_have_one_winner_each(checked, signer):
    case, slide = checked
    original = claim(signer, case, slide)
    first = race(
        [
            partial(markers.save_result, **original, narrative="First"),
            partial(markers.save_result, **original, narrative="Second"),
        ]
    )
    assert sorted(kind for kind, _ in first) == ["ok", "refused"]
    head = MarkerResultRevision.objects.get()
    review = claim(signer, case, slide)
    second = race(
        [
            partial(markers.save_result, **review, narrative="Corrected", reason="Change"),
            partial(markers.withdraw_result, **review, reason="Withdrawal"),
        ]
    )
    assert sorted(kind for kind, _ in second) == ["ok", "refused"]
    current = MarkerResultRevision.objects.get(number=2)
    assert current.previous_id == head.pk and current.case_sequence == 2
    assert MarkerResultRevision.objects.count() == 2
    assert AuditEvent.objects.filter(object_type="signout.markerresultrevision").count() == 2
    assert bool(frozen(case).markers) != current.withdrawn


def test_independent_outputs_share_one_ordered_case_history(
    checked, marker, signer, histotechnologist
):
    case, slide = checked
    (other,) = more(case, slide, histotechnologist, marker)
    done(histotechnologist, case, other)
    attempts = [
        partial(markers.save_result, **claim(signer, case, item), narrative="Example")
        for item in (slide, other)
    ]
    results = race(attempts)
    assert all(outcome == "ok" for outcome, _ in results)
    rows = MarkerResultRevision.objects.order_by("case_sequence")
    assert list(rows.values_list("number", "case_sequence")) == [(1, 1), (1, 2)]
    assert [row["output"] for row in frozen(case).markers] == [
        f"{case.number}-A1-2",
        f"{case.number}-A1-3",
    ]


def test_reassignment_commits_while_original_recorder_waits(
    checked, signer, supervisor, pathologist
):
    case, slide = checked
    attempt = partial(markers.save_result, **claim(signer, case, slide), narrative="Stale")

    def refused():
        with pytest.raises(PermissionDenied):
            attempt()

    commit_in_order(reassigning(supervisor, case, pathologist), refused)
    assert not MarkerResultRevision.objects.exists()
    assert editor(pathologist, case.pk, slide_id=slide.pk).row.may_edit


def test_waiting_choice_selection_rechecks_retirement(checked, signer, choice, supervisor):
    case, slide = checked
    attempt = partial(
        markers.save_result,
        **claim(signer, case, slide),
        choice_revision_id=current_marker_choice(choice).pk,
    )

    def refused():
        with pytest.raises(ValidationError) as refusal:
            attempt()
        assert refusal.value.code == "changed"

    retire = partial(
        update_marker_choice,
        actor=supervisor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason="Updated list.",
        is_active=False,
    )
    commit_in_order(retire, refused)
    assert not MarkerResultRevision.objects.exists()


def test_rejection_always_excludes_an_entry(checked, signer, histotechnologist):
    case, slide = checked
    result, rejected = race(
        [
            partial(markers.save_result, **claim(signer, case, slide), narrative="Entered"),
            partial(reject, histotechnologist, case, slide),
        ]
    )
    assert rejected[0] == "ok"
    assert MarkerResultRevision.objects.exists() == (result[0] == "ok")
    assert not frozen(case).markers
    assert editor(signer, case.pk, slide_id=slide.pk) is None


@pytest.mark.parametrize("withdraw_first", [True, False])
def test_photograph_withdrawal_and_recording_share_one_commit_order(
    checked, signer, assistant, supervisor, withdraw_first
):
    case, slide = checked
    (picture,) = add_photographs(
        actor=assistant, case_id=case.pk, part_id=slide.part_id, files=[photo()]
    )
    withdraw = partial(
        withdraw_attachment, actor=supervisor, attachment_id=picture.pk, reason="Example."
    )
    save = partial(markers.save_result, **claim(signer, case, slide), narrative="Example")

    def refused():
        with pytest.raises(ValidationError) as caught:
            save()
        assert caught.value.code == "changed"

    if withdraw_first:
        commit_in_order(withdraw, refused)
    else:
        commit_in_order(save, withdraw)
    picture.refresh_from_db()
    assert picture.withdrawn_at is not None
    assert MarkerResultRevision.objects.exists() != withdraw_first


def test_withdrawing_a_signed_completion_always_excludes_its_entry(completed, signer):
    case, _, event = completed
    fields = claim(signer, case, completion=event)
    result, invalidated = race(
        [
            partial(markers.save_result, **fields, narrative="Example"),
            partial(change, signer, event.order, "invalidate", reason="Fresh output requested."),
        ]
    )
    assert invalidated[0] == "ok"
    assert MarkerResultRevision.objects.exists() == (result[0] == "ok")
    assert not frozen(case, event).markers
    assert editor(signer, case.pk, completion_id=event.pk) is None


def test_write_rejects_an_earlier_snapshot(checked, signer):
    case, slide = checked
    review = claim(signer, case, slide)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            markers.save_result(**review, narrative="Old snapshot")
    assert not MarkerResultRevision.objects.exists()
