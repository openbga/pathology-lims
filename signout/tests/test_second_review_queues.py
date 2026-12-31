"""The second reviews that wait for a pathologist: the worklist's panels Second reviews asked of
you and Second reviews to close, and the dashboard's figures that count them. A figure and its
panel agree, a request is never in two people's counts, and neither page runs more queries for 40
requests than for one. Synthetic data only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from cases.tests.issued import cancel_case
from catalog.models import Priority
from signout import second_review as rules
from signout.models import SecondReview, SecondReviewPart, SecondReviewReply
from signout.services import assign_case, take_case
from signout.tests.conftest import *  # noqa: F403
from signout.tests.conftest import gross_all
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import change, draft
from signout.tests.test_dashboard import figures, listed, new_case, page
from signout.tests.test_second_review import QUESTION, REPLY, ask, close, reply

pytestmark = pytest.mark.django_db

ASKED, TO_CLOSE = "second_reviews_asked_of_me", "my_second_reviews_to_close"
ASKED_PANEL, CLOSE_PANEL = 'id="second-reviews-asked"', 'id="second-reviews-to-close"'
DRAFT = "Compound nevus, synthetic wording."


@pytest.fixture
def drafted(mine, ids, pathologist):
    """`mine` with one draft of parts A and B."""
    return draft(pathologist, mine, ids, DRAFT)


def worklist(client, user, **params):
    client.force_login(user)
    response = client.get(reverse("signout:worklist"), params)
    assert response.status_code == 200
    return response


def to_close(client, user):
    """The text and links of the reader's panel Second reviews to close, apart from the page's
    help, which speaks of the same things."""
    body = worklist(client, user).content.decode()
    return body[body.index(CLOSE_PANEL) :].split("</section>")[0]


def seen(client, user):
    """(asked, to close) as the dashboard counts them for `user`, after checking that the panels
    of their worklist hold as many rows and that each figure opens its panel, or the worklist
    itself at 0."""
    shown = figures(page(client, user, role="pathologist"))
    lists = worklist(client, user)
    body = lists.content.decode()
    counts = []
    for key, rows, panel in (
        (ASKED, lists.context["asked"], "second-reviews-asked"),
        (TO_CLOSE, lists.context["to_close"], "second-reviews-to-close"),
    ):
        count = shown[key]["count"]
        assert count == len(rows), key
        assert (f'id="{panel}"' in body) == bool(count), key
        url = reverse("signout:worklist")
        assert shown[key]["url"] == (f"{url}#{panel}" if count else url), key
        counts.append(count)
    return tuple(counts)


def reassign(supervisor, case, person):
    assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=person.pk,
        seen=case.assignments.get(replaced_by__isnull=True).pk,
        reason="Leave.",
    )


def deactivate(user):
    User.objects.filter(pk=user.pk).update(is_active=False)


# --- Whose count a request is in -----------------------------------------------------------------


def test_a_request_moves_from_the_reviewer_to_the_cases_pathologist_and_leaves_when_closed(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    assert seen(client, pathologist) == seen(client, pathologist_two) == (0, 0)
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    assert seen(client, pathologist) == (0, 0)
    assert seen(client, pathologist_two) == (1, 0)
    figure = figures(page(client, pathologist_two))[ASKED]
    assert figure["oldest_at"] == made.requested_at

    answer = reply(pathologist_two, made)
    assert seen(client, pathologist) == (0, 1)
    assert seen(client, pathologist_two) == (0, 0)
    figure = figures(page(client, pathologist))[TO_CLOSE]
    assert figure["oldest_at"] == answer.replied_at

    close(pathologist, made, "resolved")
    assert seen(client, pathologist) == seen(client, pathologist_two) == (0, 0)


def test_withdrawing_takes_a_request_out_of_the_reviewers_count(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, ids)
    close(pathologist, made, "withdrawn")
    assert seen(client, pathologist) == seen(client, pathologist_two) == (0, 0)


def test_cancelling_the_case_takes_its_requests_out_of_both(
    client, mine, ids, drafted, pathologist, pathologist_two, supervisor
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[0]]))
    ask(pathologist, mine, pathologist_two, [ids[1]])
    assert (seen(client, pathologist), seen(client, pathologist_two)) == ((0, 1), (1, 0))
    cancel_case(actor=supervisor, case_id=mine.pk, reason="Duplicate requisition.")
    assert seen(client, pathologist) == seen(client, pathologist_two) == (0, 0)


def test_a_request_whose_reviewer_can_no_longer_reply_is_the_cases_pathologists(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, [ids[0]])
    role = Group.objects.get(name="pathologist")

    deactivate(pathologist_two)
    assert seen(client, pathologist) == (0, 1)
    (row,) = rules.closing_rows(pathologist)
    assert (row.no_reply, row.replied_at) == (rules.INACTIVE, None)
    assert figures(page(client, pathologist))[TO_CLOSE]["oldest_at"] == made.requested_at
    assert "their account is now inactive" in to_close(client, pathologist)

    # Able to reply again: the request is the reviewer's once more.
    User.objects.filter(pk=pathologist_two.pk).update(is_active=True)
    assert (seen(client, pathologist), seen(client, pathologist_two)) == ((0, 0), (1, 0))

    pathologist_two.groups.remove(role)
    pathologist_two.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    assert seen(client, pathologist) == (0, 1)
    (row,) = rules.closing_rows(pathologist)
    assert row.no_reply == rules.NOT_PATHOLOGIST
    assert "no longer holds the Pathologist role" in to_close(client, pathologist)
    # Who once held the role has no rows, on a worklist or a figure.
    assert rules.asked_of(pathologist_two) == rules.closing_rows(pathologist_two) == []

    pathologist_two.groups.add(role)
    assert (seen(client, pathologist), seen(client, pathologist_two)) == ((0, 0), (1, 0))


def test_a_reviewer_who_takes_the_case_over_closes_what_they_were_asked(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    answered = ask(pathologist, mine, pathologist_two, [ids[0]])
    reply(pathologist_two, answered)
    waiting = ask(pathologist, mine, pathologist_two, [ids[1]])
    take_case(
        actor=pathologist_two,
        case_id=mine.pk,
        seen=mine.assignments.get().pk,
        reason="Specialty.",
    )
    assert (seen(client, pathologist), seen(client, pathologist_two)) == ((0, 0), (0, 2))
    first, second = rules.closing_rows(pathologist_two)
    assert (first.pk, first.own_reply, first.no_reply) == (answered.pk, True, "")
    assert (second.pk, second.own_reply, second.no_reply) == (waiting.pk, False, rules.NOW_YOURS)
    body = to_close(client, pathologist_two)
    assert "You can only withdraw it." in body
    assert "and the case is now yours" in body


def test_after_a_reassignment_a_request_counts_for_the_new_pathologist(
    client, mine, ids, drafted, pathologist, pathologist_two, supervisor, make_user
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[0]]))
    ask(pathologist, mine, pathologist_two, [ids[1]])
    successor = make_user("patho-three", "pathologist")
    reassign(supervisor, mine, successor)
    assert seen(client, pathologist) == (0, 0)
    assert seen(client, successor) == (0, 1)
    assert seen(client, pathologist_two) == (1, 0)
    assert not rules.closing_rows(successor)[0].own_reply


def test_a_request_to_close_counts_for_nobody_while_the_cases_pathologist_cannot_take_cases(
    client, mine, ids, drafted, pathologist, pathologist_two, supervisor
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, ids))
    deactivate(pathologist)
    pathologist.refresh_from_db()
    assert rules.closing_rows(pathologist) == []
    assert seen(client, pathologist_two) == (0, 0)
    assert listed(client, reverse("signout:unassigned")) == 1


# --- Who has rows --------------------------------------------------------------------------------


def test_an_administrator_and_a_former_pathologist_have_no_rows(
    client, mine, ids, drafted, pathologist, pathologist_two, make_user
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, ids))
    assert seen(client, make_user("srw-admin", "admin")) == (0, 0)

    # The case's pathologist becomes a supervisor and opens their own list of cases.
    pathologist.groups.set([Group.objects.get_or_create(name="supervisor")[0]])
    response = worklist(client, pathologist, pathologist=pathologist.pk)
    assert response.context["own"] and response.context["page_obj"].paginator.count == 1
    assert CLOSE_PANEL not in response.content.decode()


def test_the_panels_are_on_the_readers_own_worklist_only(
    client, mine, ids, drafted, pathologist, pathologist_two, supervisor
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[0]]))
    ask(pathologist, mine, pathologist_two, [ids[1]])
    for person in (pathologist, pathologist_two):
        body = worklist(client, supervisor, pathologist=person.pk).content.decode()
        assert ASKED_PANEL not in body and CLOSE_PANEL not in body


# --- The panel -----------------------------------------------------------------------------------


def test_replies_come_first_then_requests_without_one_each_oldest_first(
    mine, ids, drafted, pathologist, pathologist_two, make_user
):
    third = make_user("patho-three", "pathologist")
    gone, left = (make_user(f"patho-{name}", "pathologist") for name in ("gone", "left"))
    without = [ask(pathologist, mine, person, [ids[0]]) for person in (gone, left)]
    early = ask(pathologist, mine, pathologist_two, [ids[0]])
    late = ask(pathologist, mine, third, [ids[1]])
    # The later request is answered first.
    reply(third, late)
    reply(pathologist_two, early)
    deactivate(gone)
    deactivate(left)
    expected = [late.pk, early.pk, *(made.pk for made in without)]
    assert [row.pk for row in rules.closing_rows(pathologist)] == expected


def test_a_row_leads_to_the_close_page_and_marks_a_reply_on_an_earlier_draft(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    made = ask(pathologist, mine, pathologist_two, ids)
    reply(pathologist_two, made)
    body = to_close(client, pathologist)
    url = reverse("signout:review-close", args=[mine.pk, made.pk])
    assert f'<a href="{url}">{mine.number}, parts A, B</a>' in body
    assert "patho-two replied at" in body
    assert "earlier draft" not in body
    assert client.get(url).status_code == 200

    change(pathologist, drafted, ids, "Dysplastic nevus, synthetic wording.")
    assert rules.closing_rows(pathologist)[0].earlier_draft
    assert "The reply was given on an earlier draft." in to_close(client, pathologist)


def test_neither_page_shows_the_exchange_the_draft_or_the_patient(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[0]]))
    ask(pathologist, mine, pathologist_two, [ids[1]])
    for person in (pathologist, pathologist_two):
        for response in (page(client, person), worklist(client, person)):
            body = response.content.decode()
            for text in (QUESTION, REPLY, DRAFT, "Zzcasefamily", "Qqcasegiven"):
                assert text not in body


# --- The figures ---------------------------------------------------------------------------------


def test_the_count_ahead_of_the_default_priority_has_no_link(
    client, mine, ids, drafted, pathologist, pathologist_two
):
    reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[0]]))
    ask(pathologist, mine, pathologist_two, [ids[1]])
    for urgent in (False, True):
        if urgent:  # the laboratory makes a later priority its default
            Priority.objects.filter(is_default=True).update(is_default=False)
            Priority.objects.create(code="LATER", name="Later", position=99, is_default=True)
        default = Priority.objects.get(is_default=True)
        for person, key in ((pathologist, TO_CLOSE), (pathologist_two, ASKED)):
            response = page(client, person)
            figure = figures(response)[key]
            assert (figure["ahead"], figure["ahead_url"]) == (int(urgent), "")
            body = response.content.decode()
            definition = body[body.index('id="queue-definitions"') :]
            entry = definition[definition.index(figure["label"]) :].split("</dd>")[0]
            assert f"{int(urgent)} ahead of {default.name}." in entry
            assert "<a " not in entry


def test_the_pages_run_as_many_queries_for_one_request_as_for_forty(
    client,
    accessioner,
    accession_args,
    punch,
    formalin,
    assistant,
    supervisor,
    pathologist,
    pathologist_two,
):
    def exchange(hours):
        """A case of the pathologist's with a reply to close, and a colleague's that asks them."""
        for owner, other in ((pathologist, pathologist_two), (pathologist_two, pathologist)):
            case = new_case(accessioner, accession_args, punch, formalin, hours=hours)
            gross_all(assistant, case)
            assign_case(actor=supervisor, case_id=case.pk, pathologist=owner.pk, seen=None)
            parts = list(case.parts.values_list("pk", flat=True))
            draft(owner, case, parts)
            made = ask(owner, case, other, parts)
            if owner == pathologist:
                reply(other, made)

    def queries(name):
        client.get(reverse(name))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse(name)).status_code == 200
        return len(captured)

    names = ("dashboard", "signout:worklist")
    exchange(1)
    assert seen(client, pathologist) == (1, 1)
    one = [queries(name) for name in names]
    for hours in range(2, 41):
        exchange(hours)
    assert seen(client, pathologist) == (40, 40)
    assert [queries(name) for name in names] == one


def test_the_oldest_wait_is_the_first_reply_or_the_request_no_reply_can_come_to(
    client, mine, ids, drafted, pathologist, pathologist_two, make_user
):
    """Rows with chosen times: a request asked before every reply counts from its own time once
    its reviewer can no longer answer."""
    from django.utils import timezone

    now = timezone.now()
    gone = make_user("patho-gone", "pathologist")

    def kept(sequence, reviewer, asked_hours, replied_hours=None):
        review = SecondReview.objects.create(
            case=mine,
            sequence=sequence,
            requested_by=pathologist,
            requested_at=now - timedelta(hours=asked_hours),
            reviewer=reviewer,
            question=QUESTION,
        )
        SecondReviewPart.objects.create(review=review, part_id=ids[0])
        if replied_hours is not None:
            SecondReviewReply.objects.create(
                review=review,
                replied_by=reviewer,
                replied_at=now - timedelta(hours=replied_hours),
                text=REPLY,
            )
        return review

    replied = kept(1, pathologist_two, 50, 3)
    unanswered = kept(2, gone, 20)
    figure = figures(page(client, pathologist))[TO_CLOSE]
    assert (figure["count"], figure["oldest_at"]) == (1, replied.reply.replied_at)
    deactivate(gone)
    figure = figures(page(client, pathologist))[TO_CLOSE]
    assert (figure["count"], figure["oldest_at"]) == (2, unanswered.requested_at)
    assert [row.pk for row in rules.closing_rows(pathologist)] == [replied.pk, unanswered.pk]
