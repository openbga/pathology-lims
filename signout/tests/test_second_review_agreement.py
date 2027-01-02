"""Whether a second reviewer agreed with the draft: the answer each reply carries, what refuses a
reply without one, replies that have none, and that it decides nothing. Synthetic data only."""

from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from signout import second_review as rules
from signout.models import SecondReviewReply
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import draft, refused, remove
from signout.tests.test_second_review import REPLY, ask, close, reply, row

pytestmark = pytest.mark.django_db
LABELS = {
    "agreement": "Agreement",
    "minor": "Minor discrepancy",
    "major": "Major discrepancy",
    "opinion_only": "Opinion only",
}
GUARD = import_module("signout.migrations.0009_second_review_agreement").REVERSE_GUARD
REQUIRED = "Choose whether you agree with the draft"


@pytest.fixture
def asked(mine, ids, pathologist, pathologist_two):
    """A request about part A of `mine`, which has a draft."""
    draft(pathologist, mine, [ids[0]])
    return ask(pathologist, mine, pathologist_two, [ids[0]])


def earlier_reply(review, person):
    """A reply as the earlier release saves it: it names no agreement column."""
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO signout_secondreviewreply (review_id, replied_by_id, replied_at, text) "
            "VALUES (%s, %s, %s, %s)",
            [review.pk, person.pk, timezone.now(), REPLY],
        )


def facts(client, reader, url):
    """The page's facts of its one request."""
    client.force_login(reader)
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    return body[body.index('<dl class="vr-facts">', body.index("Request 1")) :].split("</dl>")[0]


@pytest.mark.parametrize("answer", LABELS)
def test_each_answer_is_kept_with_the_reply_and_decides_nothing(
    answer, client, mine, asked, pathologist, pathologist_two
):
    reply(pathologist_two, asked, agreement=answer)
    assert SecondReviewReply.objects.get().agreement == answer
    event = AuditEvent.objects.get(action="second_review.replied")
    assert (event.after["agreement"], event.after["reply"]) == (answer, REPLY)
    assert row(pathologist, asked).agreement == LABELS[answer]
    for name, args in (("case", [mine.pk]), ("review-close", [mine.pk, asked.pk])):
        shown = facts(client, pathologist, reverse(f"signout:{name}", args=args))
        assert "Agreement with the draft" in shown and LABELS[answer] in shown
    # It holds the sign-out like any open request, and closes like any other.
    assert rules.open_count(mine.pk) == 1
    close(pathologist, asked, "resolved")
    assert rules.open_count(mine.pk) == 0


@pytest.mark.parametrize("answer", [None, "", "Agreement", "moderate", ["minor"], True])
def test_the_service_refuses_a_reply_without_one_of_the_four(answer, asked, pathologist_two):
    refused(REQUIRED, lambda: reply(pathologist_two, asked, agreement=answer))
    assert not SecondReviewReply.objects.exists()
    assert not AuditEvent.objects.filter(action="second_review.replied").exists()


def test_the_form_starts_empty_and_a_missing_answer_keeps_the_reply(
    client, mine, asked, pathologist_two
):
    client.force_login(pathologist_two)
    url = reverse("signout:review-reply", args=[mine.pk, asked.pk])
    page = client.get(url)
    field = page.context["form"]["agreement"]
    assert field.value() is None and [label for _, label in field.field.choices] == [
        *LABELS.values()
    ]
    assert " checked" not in page.content.decode()
    assert "Your laboratory decides what makes a discrepancy minor or major." in field.help_text
    data = {"seen": rules.draft_mark(mine.pk), "text": REPLY}
    for extra in ({}, {"agreement": "moderate"}):
        page = client.post(url, data | extra)
        assert page.status_code == 200 and "agreement" in page.context["form"].errors
        assert REQUIRED in page.content.decode() and REPLY in page.content.decode()
    assert not SecondReviewReply.objects.exists()
    # A refused save keeps the answer chosen too.
    page = client.post(url, {"seen": 0, "text": REPLY, "agreement": "minor"})
    assert "changed after this page was drawn" in page.content.decode()
    assert page.context["form"]["agreement"].value() == "minor"
    assert client.post(url, data | {"agreement": "minor"}).status_code == 302
    assert SecondReviewReply.objects.get().agreement == "minor"


def test_a_reply_after_the_draft_was_removed(mine, ids, pathologist, pathologist_two):
    made = draft(pathologist, mine, [ids[0]])
    asked = ask(pathologist, mine, pathologist_two, [ids[0]])
    remove(pathologist, made)
    reply(pathologist_two, asked, agreement="opinion_only")
    shown = row(pathologist, asked)
    assert (shown.agreement, shown.replied) == ("Opinion only", "")


def test_the_earlier_release_can_still_reply_and_its_reply_reads_not_recorded(
    client, mine, asked, pathologist, pathologist_two
):
    earlier_reply(asked, pathologist_two)
    assert SecondReviewReply.objects.get().agreement is None
    for name, args in (("case", [mine.pk]), ("review-close", [mine.pk, asked.pk])):
        shown = facts(client, pathologist, reverse(f"signout:{name}", args=args))
        assert "Not recorded" in shown and REPLY in shown
    close(pathologist, asked, "resolved")


def test_a_request_without_a_reply_shows_no_answer(client, mine, asked, pathologist):
    assert row(pathologist, asked).agreement == ""
    shown = facts(client, pathologist, reverse("signout:case", args=[mine.pk]))
    assert "Agreement with the draft" not in shown and "Not recorded" not in shown


def test_the_database_refuses_other_answers_and_any_change(asked, pathologist_two):
    for answer in ("", "moderate", "Agreement"):
        with pytest.raises(IntegrityError, match="second_review_agreement"), transaction.atomic():
            SecondReviewReply.objects.create(
                review=asked,
                replied_by=pathologist_two,
                replied_at=timezone.now(),
                text=REPLY,
                agreement=answer,
            )
    earlier_reply(asked, pathologist_two)
    for value in ("agreement", "major"):
        with pytest.raises(DatabaseError), transaction.atomic():
            SecondReviewReply.objects.update(agreement=value)


def test_unapplying_is_refused_only_once_an_answer_is_recorded(
    mine, ids, asked, pathologist, pathologist_two
):
    draft(pathologist, mine, [ids[1]])
    with connection.cursor() as cursor:
        earlier_reply(asked, pathologist_two)
        cursor.execute(GUARD)
        reply(pathologist_two, ask(pathologist, mine, pathologist_two, [ids[1]]))
        with (
            pytest.raises(DatabaseError, match="Refusing to unapply signout.0009"),
            transaction.atomic(),
        ):
            cursor.execute(GUARD)


@pytest.mark.django_db(transaction=True)
def test_an_upgrade_keeps_an_earlier_reply_and_leaves_its_answer_out(
    asked, pathologist, pathologist_two
):
    assert connection.settings_dict["NAME"].startswith("test_")
    heads = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("signout", "0008_second_review")])
        earlier_reply(asked, pathologist_two)
        MigrationExecutor(connection).migrate(heads)
        shown = row(pathologist, asked)
        assert (shown.reply, shown.agreement) == (REPLY, "Not recorded")
    finally:
        MigrationExecutor(connection).migrate(heads)
