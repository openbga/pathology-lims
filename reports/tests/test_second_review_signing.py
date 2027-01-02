"""A case is not signed out while one of its second reviews is open (reports.rules), and the
exchange never reaches the report. Synthetic data only."""

import pytest
from django.core.exceptions import ValidationError

from reports.models import ReportVersion
from reports.rules import OPEN_REVIEWS
from reports.selectors import preview_content, signing_blockers
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import nothing_signed, part_ids, sign
from signout import second_review

QUESTION = "Zzquestion: is the margin involved?"
REPLY = "Zzreply: the margin is clear."
NOTE = "Zznote: agreed, draft kept."


@pytest.fixture
def colleague(make_user):  # noqa: F405
    return make_user("second-look", "pathologist")


def asked(signer, drafted, colleague):
    return second_review.ask_review(
        actor=signer,
        case_id=drafted.pk,
        reviewer=colleague.pk,
        parts=part_ids(drafted)[:1],
        question=QUESTION,
        seen=second_review.draft_mark(drafted.pk),
    )


def test_an_open_review_holds_the_sign_out_until_it_is_closed(signer, drafted, colleague):
    review = asked(signer, drafted, colleague)
    message = OPEN_REVIEWS.format(count=1)
    assert message in signing_blockers(signer, drafted.pk)
    with pytest.raises(ValidationError, match="Resolve or withdraw each open second review"):
        sign(signer, drafted, seen="")
    assert nothing_signed()

    mark = second_review.draft_mark(drafted.pk)
    second_review.reply_review(
        actor=colleague,
        case_id=drafted.pk,
        review_id=review.pk,
        agreement="major",
        text=REPLY,
        seen=mark,
    )
    assert message in signing_blockers(signer, drafted.pk)
    second_review.close_review(
        actor=signer,
        case_id=drafted.pk,
        review_id=review.pk,
        outcome="resolved",
        note=NOTE,
        seen=f"replied.{mark}",
    )
    assert message not in signing_blockers(signer, drafted.pk)
    sign(signer, drafted)
    version = ReportVersion.objects.with_content().get()
    content = str(version.content)
    for text in (QUESTION, REPLY, NOTE):
        assert text not in content


def test_the_preview_does_not_show_the_exchange(signer, drafted, colleague):
    asked(signer, drafted, colleague)
    assert QUESTION not in str(preview_content(signer, drafted.pk).content)
