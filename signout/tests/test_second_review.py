"""Second review before sign-out: asking, replying, resolving and withdrawing, the refusals, the
flag on a reply given on an earlier draft, the kept history and the pages. Synthetic data only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F
from django.urls import reverse

from core.models import AuditEvent
from signout import second_review as rules
from signout.models import (
    SecondReview,
    SecondReviewClosure,
    SecondReviewReply,
    SecondReviewRevision,
)
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import change, draft, refused, remove

QUESTION = "Is the junctional component atypical at the lateral edge?"
REPLY = "No atypia at the lateral edge; I agree with the draft."


@pytest.fixture
def drafted(mine, ids, pathologist):
    """`mine` with a draft of part A and a draft of part B."""
    return draft(pathologist, mine, [ids[0]]), draft(pathologist, mine, [ids[1]], "Dermatofibroma.")


def ask(actor, case, reviewer, parts, *, question=QUESTION, seen=None):
    return rules.ask_review(
        actor=actor,
        case_id=case.pk,
        reviewer=reviewer.pk,
        parts=parts,
        question=question,
        seen=rules.draft_mark(case.pk) if seen is None else seen,
    )


def reply(actor, review, *, agreement="agreement", text=REPLY, seen=None):
    return rules.reply_review(
        actor=actor,
        case_id=review.case_id,
        review_id=review.pk,
        agreement=agreement,
        text=text,
        seen=rules.draft_mark(review.case_id) if seen is None else seen,
    )


def close(actor, review, outcome, *, note="Discussed; draft kept as written.", seen=None):
    if seen is None:
        state = "replied" if SecondReviewReply.objects.filter(review=review).exists() else "asked"
        seen = f"{state}.{rules.draft_mark(review.case_id)}"
    return rules.close_review(
        actor=actor,
        case_id=review.case_id,
        review_id=review.pk,
        outcome=outcome,
        note=note,
        seen=seen,
    )


def row(user, review):
    return rules.review_of(user, review.case_id, review.pk)


# --- The exchange --------------------------------------------------------------------------------


def test_ask_reply_and_resolve_keep_who_when_and_which_revisions(
    mine, ids, drafted, pathologist, pathologist_two
):
    first, _second = drafted
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    assert made.sequence == 1
    assert row(pathologist, made).asked == "draft of A, revision 1"
    assert [r.pk for r in rules.asked_of(pathologist_two)] == [made.pk]
    assert rules.open_count(mine.pk) == 1

    reply(pathologist_two, made)
    shown = row(pathologist, made)
    assert shown.reply == REPLY and shown.replied_by and shown.replied == "draft of A, revision 1"
    assert not shown.changed_since_reply
    assert rules.asked_of(pathologist_two) == []

    closed = close(pathologist, made, "resolved")
    assert closed.outcome == "resolved"
    assert rules.open_count(mine.pk) == 0
    actions = list(
        AuditEvent.objects.filter(object_type="signout.secondreview")
        .order_by("occurred_at", "id")
        .values_list("action", flat=True)
    )
    assert actions == [
        "second_review.asked",
        "second_review.replied",
        "second_review.resolved",
    ]
    # The assignment and signing authority are unchanged.
    assert mine.assignments.get(replaced_by__isnull=True).pathologist == pathologist


def test_a_reply_on_an_earlier_draft_is_flagged_and_another_review_may_be_asked(
    mine, ids, drafted, pathologist, pathologist_two
):
    first, _second = drafted
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    reply(pathologist_two, made)
    change(pathologist, first, [ids[0]], "Dysplastic nevus with mild atypia.")
    shown = row(pathologist, made)
    assert shown.changed_since_reply
    assert shown.replied == "draft of A, revision 1"
    again = ask(pathologist, mine, pathologist_two, [ids[0]])
    assert row(pathologist, again).asked == "draft of A, revision 2"
    assert rules.open_count(mine.pk) == 2


def test_removing_the_draft_also_flags_the_reply(mine, ids, drafted, pathologist, pathologist_two):
    first, _second = drafted
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    reply(pathologist_two, made)
    remove(pathologist, first)
    assert row(pathologist, made).changed_since_reply


def test_withdraw_before_the_reply_then_no_reply_is_taken(
    mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, ids)
    close(pathologist, made, "withdrawn", note="Answered at the consensus conference.")
    assert row(pathologist, made).outcome_label == "Withdrawn"
    refused("closed already", lambda: reply(pathologist_two, made))


def test_a_new_pathologist_of_the_case_closes_its_requests(
    mine, ids, drafted, pathologist, pathologist_two, supervisor, make_user
):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    successor = make_user("patho-three", "pathologist")
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=successor.pk,
        seen=mine.assignments.get().pk,
        reason="Leave.",
    )
    refused("only the case's pathologist", lambda: close(pathologist, made, "withdrawn"))
    close(successor, made, "withdrawn", note="Taken over; question no longer needed.")


# --- Refusals ------------------------------------------------------------------------------------


def test_only_the_case_pathologist_asks(mine, ids, drafted, pathologist, pathologist_two):
    refused("only the case's pathologist", lambda: ask(pathologist_two, mine, pathologist, ids))


def test_the_reviewer_is_another_active_pathologist(
    mine, ids, drafted, pathologist, assistant, make_user
):
    refused("cannot review your own case", lambda: ask(pathologist, mine, pathologist, ids))
    refused("Pathologist role", lambda: ask(pathologist, mine, assistant, ids))
    gone = make_user("patho-gone", "pathologist", is_active=False)
    refused("Pathologist role", lambda: ask(pathologist, mine, gone, ids))


def test_parts_need_a_draft_and_a_question(mine, ids, pathologist, pathologist_two):
    draft(pathologist, mine, [ids[0]])
    refused("Part B has no diagnosis draft", lambda: ask(pathologist, mine, pathologist_two, ids))
    refused(
        "Give the question", lambda: ask(pathologist, mine, pathologist_two, [ids[0]], question=" ")
    )
    refused("Choose at least one part", lambda: ask(pathologist, mine, pathologist_two, []))


def test_a_page_drawn_before_a_draft_change_is_refused(
    mine, ids, drafted, pathologist, pathologist_two
):
    first, _second = drafted
    mark = rules.draft_mark(mine.pk)
    made = ask(pathologist, mine, pathologist_two, [ids[0]], seen=mark)
    change(pathologist, first, [ids[0]], "Changed meanwhile.")
    refused("changed after this page was drawn", lambda: reply(pathologist_two, made, seen=mark))
    refused(
        "changed after this page was drawn",
        lambda: ask(pathologist, mine, pathologist_two, [ids[1]], seen=mark),
    )
    refused(
        "changed after this page was drawn",
        lambda: close(pathologist, made, "withdrawn", seen=f"asked.{mark}"),
    )


def test_the_same_reviewer_is_not_asked_twice_while_a_reply_is_awaited(
    mine, ids, drafted, pathologist, pathologist_two
):
    ask(pathologist, mine, pathologist_two, [ids[0]])
    refused("has not replied yet", lambda: ask(pathologist, mine, pathologist_two, ids))
    ask(pathologist, mine, pathologist_two, [ids[1]])


def test_only_the_reviewer_replies_and_only_once(
    mine, ids, drafted, pathologist, pathologist_two, make_user
):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    third = make_user("patho-three", "pathologist")
    for other in (third, pathologist):
        with pytest.raises(PermissionDenied, match="only they reply"):
            reply(other, made)
    reply(pathologist_two, made)
    refused("has its reply already", lambda: reply(pathologist_two, made))


def test_resolving_waits_for_the_reply_and_a_closed_request_stays_closed(
    mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    refused("Wait for the reply", lambda: close(pathologist, made, "resolved"))
    refused("Say how the question", lambda: close(pathologist, made, "withdrawn", note=""))
    close(pathologist, made, "withdrawn")
    refused("closed already", lambda: close(pathologist, made, "withdrawn"))


def test_a_reply_seen_on_the_close_page_must_still_be_the_state(
    mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    asked_claim = f"asked.{rules.draft_mark(mine.pk)}"
    reply(pathologist_two, made)
    refused(
        "changed after this page was drawn",
        lambda: close(pathologist, made, "withdrawn", seen=asked_claim),
    )


def test_a_cancelled_case_takes_no_review(
    mine, ids, drafted, pathologist, pathologist_two, supervisor
):
    from cases.tests.issued import cancel_case

    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    cancel_case(actor=supervisor, case_id=mine.pk, reason="Duplicate requisition.")
    assert rules.asked_of(pathologist_two) == []
    refused("cancelled", lambda: reply(pathologist_two, made))


# --- Kept as written -----------------------------------------------------------------------------


@pytest.mark.parametrize("model", [SecondReview, SecondReviewRevision, SecondReviewReply])
def test_rows_are_never_changed_or_deleted(model, mine, ids, drafted, pathologist, pathologist_two):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    reply(pathologist_two, made)
    for change_rows in (
        lambda: model.objects.all().update(id=F("id")),
        lambda: model.objects.all().delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change_rows()


def test_the_database_refuses_resolving_without_a_reply(
    mine, ids, drafted, pathologist, pathologist_two
):
    from django.utils import timezone

    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    with pytest.raises(DatabaseError), transaction.atomic():
        SecondReviewClosure.objects.create(
            review=made,
            outcome="resolved",
            note="No reply.",
            closed_by=pathologist,
            closed_at=timezone.now(),
        )


# --- Pages ---------------------------------------------------------------------------------------


def test_the_exchange_through_the_pages(
    client, mine, ids, drafted, pathologist, pathologist_two, assistant
):
    case_url = reverse("signout:case", args=[mine.pk])
    client.force_login(pathologist)
    page = client.get(case_url)
    assert b"Ask for a second review" in page.content
    ask_url = reverse("signout:review-ask", args=[mine.pk])
    assert client.get(ask_url).status_code == 200
    answer = client.post(
        ask_url,
        {
            "seen": rules.draft_mark(mine.pk),
            "reviewer": pathologist_two.pk,
            "parts": [ids[0]],
            "question": QUESTION,
        },
    )
    assert answer.status_code == 302
    made = SecondReview.objects.get()

    client.force_login(pathologist_two)
    worklist = client.get(reverse("signout:worklist"))
    assert b"Second reviews asked of you" in worklist.content
    reply_url = reverse("signout:review-reply", args=[mine.pk, made.pk])
    page = client.get(reply_url)
    assert page.status_code == 200 and QUESTION.encode() in page.content
    answer = client.post(
        reply_url,
        {"seen": rules.draft_mark(mine.pk), "agreement": "agreement", "text": REPLY},
    )
    assert answer.status_code == 302

    client.force_login(assistant)
    assert REPLY.encode() in client.get(case_url).content
    assert client.get(reply_url).status_code == 403
    assert client.get(reverse("signout:review-close", args=[mine.pk, made.pk])).status_code == 403

    client.force_login(pathologist)
    close_url = reverse("signout:review-close", args=[mine.pk, made.pk])
    assert client.get(close_url).status_code == 200
    answer = client.post(
        close_url,
        {
            "seen": f"replied.{rules.draft_mark(mine.pk)}",
            "outcome": "resolved",
            "note": "Agreed with the reviewer.",
        },
    )
    assert answer.status_code == 302
    assert row(pathologist, made).outcome == "resolved"


def test_a_refused_ask_keeps_what_was_typed(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    client.force_login(pathologist)
    page = client.post(
        reverse("signout:review-ask", args=[mine.pk]),
        {"seen": 0, "reviewer": pathologist_two.pk, "parts": [ids[0]], "question": QUESTION},
    )
    assert page.status_code == 200
    assert b"changed after this page was drawn" in page.content
    assert QUESTION.encode() in page.content
    assert not SecondReview.objects.exists()


def test_staff_who_do_not_read_drafts_see_no_exchange(
    client, mine, ids, drafted, pathologist, pathologist_two, histotechnologist
):
    ask(pathologist, mine, pathologist_two, [ids[0]])
    client.force_login(histotechnologist)
    page = client.get(reverse("signout:case", args=[mine.pk]))
    assert page.status_code == 200
    assert QUESTION.encode() not in page.content
    assert client.get(reverse("signout:review-ask", args=[mine.pk])).status_code == 403


def test_an_unknown_request_answers_404(client, mine, pathologist):
    client.force_login(pathologist)
    assert client.get(reverse("signout:review-reply", args=[mine.pk, 999999])).status_code == 404


def test_validation_error_type_is_a_refusal(mine, pathologist):
    with pytest.raises(ValidationError):
        rules.ask_review(
            actor=pathologist, case_id=mine.pk, reviewer="x", parts=[], question="", seen=0
        )


# --- Review fixes --------------------------------------------------------------------------------


def test_a_reviewer_who_takes_the_case_over_neither_replies_nor_resolves_their_own_reply(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    first = ask(pathologist, mine, pathologist_two, [ids[0]])
    second = ask(pathologist, mine, pathologist_two, [ids[1]])
    reply(pathologist_two, second)
    from signout.services import take_case

    take_case(
        actor=pathologist_two,
        case_id=mine.pk,
        seen=mine.assignments.get().pk,
        reason="Specialty.",
    )
    refused("you cannot review your own case", lambda: reply(pathologist_two, first))
    assert rules.asked_of(pathologist_two) == []
    refused(
        "You replied to this request yourself", lambda: close(pathologist_two, second, "resolved")
    )
    close(pathologist_two, second, "withdrawn", note="Took the case over.")
    client.force_login(pathologist_two)
    page = client.get(reverse("signout:review-close", args=[mine.pk, first.pk]))
    assert b'value="resolved"' not in page.content


def test_the_database_keeps_parts_revisions_and_replies_to_their_own_request(
    mine, ids, drafted, pathologist, pathologist_two, another_case
):
    from django.utils import timezone

    from signout.models import SecondReviewPart

    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    elsewhere = another_case.parts.first()
    with pytest.raises(DatabaseError), transaction.atomic():
        SecondReviewPart.objects.create(review=made, part=elsewhere)
    with pytest.raises(DatabaseError), transaction.atomic():
        SecondReviewReply.objects.create(
            review=made, replied_by=pathologist, replied_at=timezone.now(), text="Not mine."
        )


def test_a_cancelled_case_closes_its_review_pages(
    client, mine, ids, drafted, pathologist, pathologist_two, supervisor
):
    from cases.tests.issued import cancel_case

    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    cancel_case(actor=supervisor, case_id=mine.pk, reason="Duplicate requisition.")
    client.force_login(pathologist_two)
    reply_url = reverse("signout:review-reply", args=[mine.pk, made.pk])
    assert client.get(reply_url).status_code == 404
    assert reply_url.encode() not in client.get(reverse("signout:worklist")).content


def test_the_review_list_reads_a_fixed_number_of_queries(
    mine, ids, drafted, pathologist, pathologist_two, make_user, django_assert_max_num_queries
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def count():
        with CaptureQueriesContext(connection) as seen:
            rules.case_reviews(pathologist, mine.pk)
        return len(seen)

    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    reply(pathologist_two, made)
    once = count()
    for number in range(3):
        other = make_user(f"patho-more-{number}", "pathologist")
        extra = ask(pathologist, mine, other, ids)
        reply(other, extra)
    assert count() == once


def test_the_pages_tell_a_reviewer_who_took_the_case_over(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    from signout.services import take_case

    waiting = ask(pathologist, mine, pathologist_two, [ids[0]])
    answered = ask(pathologist, mine, pathologist_two, [ids[1]])
    reply(pathologist_two, answered)
    take_case(
        actor=pathologist_two, case_id=mine.pk, seen=mine.assignments.get().pk, reason="Leave."
    )
    client.force_login(pathologist_two)
    page = client.get(reverse("signout:review-reply", args=[mine.pk, waiting.pk]), follow=True)
    assert b"you cannot review your own case" in page.content
    page = client.get(reverse("signout:review-close", args=[mine.pk, answered.pk]))
    assert b"You gave this reply yourself" in page.content
