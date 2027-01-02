"""Second review agreement by month: each reply counts once in the month it was given, and every
count opens the replies it counted. Synthetic data only."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from cases.tests.issued import cancel_case
from catalog.models import CaseType
from core import quality
from core.models import AccessRecord
from histology.tests.test_rejected_slides import seal
from requisitions.tests.conftest import *  # noqa: F403 - synthetic case workflow fixtures
from requisitions.tests.helpers import gross
from signout import second_review
from signout.diagnosis import save_diagnosis
from signout.models import SecondReviewReply
from signout.services import assign_case
from tests.test_quality_indicators import PAGE, TICK, moment, records, tables
from tests.test_quality_indicators import clock as clock
from tests.test_quality_indicators import laboratory as laboratory
from tests.test_quality_indicators import receive as receive
from tests.test_quality_indicators import review as review

pytestmark = pytest.mark.django_db
KEY = "second-reviews"
COHORTS = ("all", "agreement", "minor", "major", "opinion-only", "not-recorded")
QUESTION, REPLY, DRAFT = "Zzquestion about the margin?", "Zzreply, clear.", "Zzdraft nevus."


@pytest.fixture
def colleague(make_user):
    return make_user("second-look", "pathologist")


@pytest.fixture
def at(monkeypatch):
    """Pin the clock that dates requests, replies and closures."""

    def pin(now):
        reading = SimpleNamespace(now=lambda: now, localtime=timezone.localtime)
        monkeypatch.setattr("signout.second_review.timezone", reading)

    return pin


@pytest.fixture
def case_of(receive, assistant, supervisor, signer):
    """A drafted case of the signer's, ready for review."""

    def make(**options):
        case = receive(moment(1, 5), **options)
        for part in case.parts.all():
            gross(assistant, part)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        parts = list(case.parts.order_by("sequence").values_list("pk", flat=True))
        save_diagnosis(actor=signer, case_id=case.pk, parts=parts, text=DRAFT)
        return case

    return make


@pytest.fixture
def answered(at, signer, colleague):
    """A request about every part of a case, replied to at a moment. Without an answer, the reply
    is saved as the earlier release saves it."""

    def make(case, moment, answer="agreement"):
        at(moment)
        mark = second_review.draft_mark(case.pk)
        made = second_review.ask_review(
            actor=signer,
            case_id=case.pk,
            reviewer=colleague.pk,
            parts=list(case.parts.values_list("pk", flat=True)),
            question=QUESTION,
            seen=mark,
        )
        if answer is None:
            SecondReviewReply.objects.create(
                review=made, replied_by=colleague, replied_at=moment, text=REPLY
            )
        else:
            second_review.reply_review(
                actor=colleague,
                case_id=case.pk,
                review_id=made.pk,
                agreement=answer,
                text=REPLY,
                seen=mark,
            )
        return made

    return make


def closed(signer, review, outcome):
    second_review.close_review(
        actor=signer,
        case_id=review.case_id,
        review_id=review.pk,
        outcome=outcome,
        note="Synthetic note.",
        seen=f"replied.{second_review.draft_mark(review.case_id)}",
    )


def counts(row):
    return tuple(row[cohort]["count"] for cohort in COHORTS)


def check_lists(client, row):
    """Every count opens as many replies, and the five answers add up to all of them."""
    listed = {
        cohort: {
            (entry["case_pk"], entry["request_number"])
            for entry in records(client, row[cohort], row[cohort]["count"])
        }
        for cohort in COHORTS
    }
    everything = listed.pop("all")
    assert sum(len(part) for part in listed.values()) == len(everything)
    assert set().union(*listed.values()) == everything
    return everything


def test_each_answer_counts_and_the_share_leaves_out_replies_that_compared_nothing(
    review, case_of, answered, signer
):
    case = case_of()
    series = tables(review)[KEY]
    assert [counts(row) for row in series] == [(0,) * 6] * 13
    assert {row["rate"] for row in series} == {None}
    assert "Unavailable" in table_of(review)
    for answer in ("opinion_only", None):
        closed(signer, answered(case, moment(3, 2), answer), "resolved")
    march = tables(review)[KEY][1]
    assert counts(march) == (2, 0, 0, 0, 1, 1) and march["rate"] is None
    for answer in ("agreement", "agreement", "minor", "major", "agreement", "agreement"):
        closed(signer, answered(case, moment(3, 3), answer), "resolved")
    march = tables(review)[KEY][1]
    assert counts(march) == (8, 4, 1, 1, 1, 1)
    assert march["rate"] == Decimal("66.7")
    assert "66.7%" in table_of(review)
    assert len(check_lists(review, march)) == 8


def table_of(client):
    body = client.get(PAGE).content.decode()
    return body[body.index(f'aria-labelledby="{KEY}"') :].split("</table>")[0]


def test_a_reply_counts_in_its_month_by_the_laboratorys_calendar_whatever_came_next(
    review, clock, case_of, answered, signer
):
    first, second = case_of(), case_of()
    april = moment(4, 1)
    last_of_march = answered(first, april - TICK, "minor")
    resolved = answered(first, april, "agreement")
    withdrawn = answered(second, april + timedelta(days=1), "major")
    closed(signer, resolved, "resolved")
    closed(signer, withdrawn, "withdrawn")
    calculated = moment(4, 11, 12)
    answered(second, calculated - TICK, "opinion_only")
    answered(first, calculated, "agreement")  # at the calculation itself: not before it
    with timezone.override("Asia/Tokyo"):
        current, march = tables(review)[KEY][:2]
        assert counts(march) == (1, 0, 1, 0, 0, 0)
        assert check_lists(review, march) == {(first.pk, last_of_march.sequence)}
        assert counts(current) == (3, 1, 0, 1, 1, 0) and current["rate"] == Decimal("50.0")
        assert check_lists(review, current) == {
            (first.pk, resolved.sequence),
            (second.pk, withdrawn.sequence),
            (second.pk, 2),
        }
        # A later visit to the same link keeps its calculation time.
        clock(moment(4, 12))
        check_lists(review, current)
        assert counts(tables(review)[KEY][0]) == (4, 2, 0, 1, 1, 0)


def test_a_request_without_a_reply_a_cancelled_case_and_a_demonstration_case(
    review, lab, supervisor, at, case_of, answered, signer, colleague, demonstration_patient
):
    waiting, cancelled = case_of(), case_of()
    at(moment(3, 1))
    second_review.ask_review(
        actor=signer,
        case_id=waiting.pk,
        reviewer=colleague.pk,
        parts=list(waiting.parts.values_list("pk", flat=True)),
        question=QUESTION,
        seen=second_review.draft_mark(waiting.pk),
    )
    answered(cancelled, moment(3, 2), "major")
    demonstration = case_of(patient=demonstration_patient, demonstration=True)
    answered(demonstration, moment(3, 3), "minor")
    march = tables(review)[KEY][1]
    assert counts(march) == (1, 0, 0, 1, 0, 0)
    cancel_case(actor=supervisor, case_id=cancelled.pk, reason="Duplicate requisition.")
    # The list opened from the earlier count drops the case, without a notice.
    page = review.get(march["major"]["url"])
    assert page.context["page_obj"].paginator.count == 0
    assert 'id="quality-reading-changed"' not in page.content.decode()
    assert counts(tables(review)[KEY][1]) == (0,) * 6
    seal(lab, supervisor)
    march = tables(review)[KEY][1]
    assert counts(march) == (1, 0, 1, 0, 0, 0)
    (entry,) = records(review, march["minor"], 1)
    assert entry["demonstration"] and entry["case_pk"] == demonstration.pk


def test_a_list_names_the_reply_and_opens_the_case_without_the_exchange(
    review, case_of, answered, punch, formalin, patient, signer, colleague, surgical
):
    other = CaseType.objects.exclude(pk=surgical.pk).filter(kind=surgical.kind).first()
    other = other or CaseType.objects.create(
        code="ZZTYPE", name="Synthetic type", prefix="ZZ", kind=surgical.kind
    )
    parts = [
        {"site_text": side, "procedure": punch, "fixative": formalin} for side in ("Left", "Right")
    ]
    first, second = case_of(parts=parts), case_of(case_type=other)
    answered(first, moment(3, 2), "minor")
    answered(second, moment(3, 3), None)
    march = tables(review)[KEY][1]
    reads = AccessRecord.objects.count()
    page = review.get(march["all"]["url"])
    body = page.content.decode()
    main = body[body.index("<main") :]
    newest, oldest = page.context["page_obj"]
    assert (newest["agreement"], newest["parts"]) == ("Not recorded", "A")
    assert (oldest["agreement"], oldest["parts"]) == ("Minor discrepancy", "A, B")
    assert "Request 1 · Parts A, B" in main and "Request 1 · Part A<" in main
    assert f"{surgical.code} · {surgical.name}" in main
    assert f'{reverse("signout:case", args=[first.pk])}#second-review"' in main
    assert (
        'id="second-review"'
        in review.get(reverse("signout:case", args=[first.pk])).content.decode()
    )
    for private in (
        QUESTION,
        REPLY,
        DRAFT,
        patient.number,
        patient.family_name,
        str(signer),
        str(colleague),
    ):
        assert private not in body
    assert AccessRecord.objects.count() == reads + 1  # the case page opened above
    for sort, expected in (
        ("replied", [first, second]),
        ("-replied", [second, first]),
        ("type", sorted([first, second], key=lambda case: case.case_type.code)),
        ("-type", sorted([first, second], key=lambda case: case.case_type.code, reverse=True)),
    ):
        rows = review.get(march["all"]["url"], {"sort": sort}).context["page_obj"]
        assert [entry["case_pk"] for entry in rows] == [case.pk for case in expected], sort


def test_only_supervisors_and_administrators_open_the_lists(
    review, make_user, clinic, case_of, answered
):
    case = case_of()
    answered(case, moment(3, 2), "minor")
    url = tables(review)[KEY][1]["minor"]["url"]
    review.force_login(make_user("quality-admin", "admin"))
    assert case.number in review.get(url).content.decode()
    for user in (
        make_user("quality-portal", client=clinic),
        *(
            make_user(f"quality-{role}", role, grant=True)
            for role in ROLES
            if role not in {"admin", "supervisor"}
        ),
    ):
        review.force_login(user)
        response = review.get(url)
        assert response.status_code == 403 and case.number not in response.content.decode()
    review.logout()
    assert review.get(url).status_code == 302


def test_one_reply_and_forty_run_as_many_queries(review, supervisor, case_of, answered):
    def cost():
        with CaptureQueriesContext(connection) as page:
            march = tables(review)[KEY][1]
        with CaptureQueriesContext(connection) as listed:
            records(review, march["all"], march["all"]["count"])
        return len(page), len(listed)

    answered(case_of(), moment(3, 2))
    cost()
    one = cost()
    for index in range(39):
        answered(case_of(), moment(3, 3, index % 24), ("minor", "major", None)[index % 3])
    assert cost() == one
    scope = quality.reading(supervisor, moment(4, 11, 12))
    with CaptureQueriesContext(connection) as queries:
        assert quality.reply_counts(scope)[1]["all"] == 40
    assert len(queries) == 1


def test_an_unknown_answer_opens_no_list(review):
    for cohort in ("opinion_only", "moderate", "reason"):
        url = reverse("quality-records", args=["2024-03", KEY, cohort])
        assert review.get(url).status_code == 400
