"""Reviewing a clinical test's result: who may, what is refused, what is kept, the list of results
to review and the review form, and what the database refuses whatever writes it. Synthetic data
only."""

from datetime import timedelta
from decimal import Decimal
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import CAPABILITIES, REVIEW_RESULTS_CAPABILITY
from cases.services import accession_case
from cases.tests import issued
from clinical import reviews, services
from clinical.models import ClinicalResult, ClinicalResultReview
from clinical.selectors import results_to_review
from clinical.tests.conftest import allow_results, allow_review
from clinical.tests.test_orders import WHY, cancel, database_refuses, place, refused
from clinical.tests.test_pages import main
from clinical.tests.test_result_pages import said
from clinical.tests.test_results import SECRET, record
from core.models import AccessRecord, AuditEvent
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db
LIST = "/clinical/to-review/"


def mark(actor, order, result=1):
    return reviews.review_result(
        actor=actor, case_id=order.part.case_id, order_id=order.pk, result=result
    )


def url_of(order):
    return reverse("clinical:review", args=[order.part.case_id, order.pk])


def case_url(order):
    return reverse("cases:detail", args=[order.part.case_id])


@pytest.fixture
def order(accessioner, specimen, count):
    return place(accessioner, specimen, count)[0]


@pytest.fixture
def result(recorder, order):
    return record(recorder, order, Decimal("141.5"), "None", SECRET)


# --- Reviewing ----------------------------------------------------------------------------------


def test_a_result_is_reviewed_once_and_leaves_the_list(reviewer, supervisor, order, result):
    assert [row.pk for row in results_to_review(reviewer)] == [result.pk]
    review = mark(reviewer, order)
    assert (review.result, review.reviewed_by) == (result, reviewer)
    assert review.reviewed_at >= result.recorded_at
    event = AuditEvent.objects.get(action="clinical_result.reviewed")
    assert (event.actor, event.object_id) == (reviewer, str(result.pk))
    assert event.after == {
        "case": order.part.case_id,
        "specimen": "A",
        "test": "CNT",
        "test_version": order.test_version.sequence,
        "order": order.pk,
        "result": 1,
    }
    assert not results_to_review(reviewer).exists()
    refused(reviews.REVIEWED, mark, allow_review(supervisor), order)
    assert ClinicalResultReview.objects.count() == 1


def test_only_the_people_the_laboratory_names_review_results(
    make_user, accessioner, supervisor, recorder, clinic, order, result
):
    admin = make_user("every-role", "admin")
    portal = allow_review(make_user("portal-person", client=clinic))
    for person in (accessioner, supervisor, recorder, admin, portal):
        with pytest.raises(PermissionDenied):
            mark(person, order)
    billing = allow_review(make_user("named", "billing"))
    billing.user_permissions.clear()  # taken away after the page was opened
    with pytest.raises(PermissionDenied):
        mark(type(billing).objects.get(pk=billing.pk), order)
    assert mark(allow_review(billing), order)
    assert REVIEW_RESULTS_CAPABILITY in CAPABILITIES


def test_nobody_reviews_what_they_recorded(reviewer, recorder, order, result):
    refused(reviews.OWN, mark, allow_review(recorder), order)
    # Whoever corrects a result recorded the result that stands, so another person reviews it.
    record(allow_results(reviewer), order, Decimal(14), "None", "", expected=1, why=WHY)
    refused(reviews.OWN, mark, reviewer, order, 2)
    assert mark(recorder, order, 2).result.sequence == 2


def test_a_correction_needs_a_review_of_its_own(recorder, reviewer, order, result):
    first = mark(reviewer, order)
    again = record(recorder, order, Decimal(14), "None", "", expected=1, why=WHY)
    assert [row.pk for row in results_to_review(reviewer)] == [again.pk]
    for seen in (1, 3, None, "2"):  # only the result that stands, and only when it was seen
        refused(reviews.CHANGED, mark, reviewer, order, seen)
    second = mark(reviewer, order, 2)
    assert set(ClinicalResultReview.objects.all()) == {first, second}


def test_what_takes_no_review(
    recorder,
    reviewer,
    accessioner,
    supervisor,
    case,
    specimen,
    order,
    result,
    protein,
    glucose,
    reason,
    clinical_args,
):
    other = accession_case(actor=accessioner, **clinical_args())
    refused(
        services.ORDER_MISSING,
        reviews.review_result,
        actor=reviewer,
        case_id=other.pk,
        order_id=order.pk,
        result=1,
    )
    (waiting, gone) = place(accessioner, specimen, glucose, protein)
    refused(reviews.NO_RESULT, mark, reviewer, waiting, 0)
    record(recorder, gone, "Trace")
    services.cancel_order(
        actor=accessioner, case_id=case.pk, order_id=gone.pk, reason=WHY, result=1
    )
    refused(reviews.CANCELLED, mark, reviewer, gone)
    assert [row.pk for row in results_to_review(reviewer)] == [result.pk]

    # A hold stops the review until it is resolved; a rejection and a closed case end it.
    issue = raised(accessioner, case, reason)
    refused(reviews.HELD, mark, reviewer, order)
    assert [row.held for row in results_to_review(reviewer)] == [True]
    decided(accessioner, issue)
    assert [row.held for row in results_to_review(reviewer)] == [False]
    issue = raised(accessioner, case, reason, specimen)
    decided(accessioner, issue, "reject", reviewed_material=True)
    refused("A rejected part takes no new work.", mark, reviewer, order)
    assert not results_to_review(reviewer).exists()
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    refused("This case is closed", mark, reviewer, order)
    assert not ClinicalResultReview.objects.exists()


def test_the_result_of_a_cancelled_case_leaves_the_list(reviewer, supervisor, case, result):
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    assert not results_to_review(reviewer).exists()


# --- The list and the form ----------------------------------------------------------------------


def test_a_result_is_reviewed_from_the_list_and_shown_so_on_the_case(
    client, recorder, reviewer, accessioner, order, result
):
    record(recorder, order, Decimal(14), "None", SECRET, expected=1, why=WHY)
    client.force_login(reviewer)
    listed = client.get(LIST, {"sort": "test"})
    link = f"{url_of(order)}?from=list&amp;list=sort%3Dtest"
    assert link in main(listed) and "Correction" in main(listed)
    assert SECRET not in main(listed) and "14.0" not in main(listed)
    shown = main(client.get(case_url(order)))
    assert "Result corrected" in shown and "Review result" in shown and SECRET in shown

    before = AccessRecord.objects.count()
    url = link.replace("&amp;", "&")
    form = client.get(url)
    assert form.headers["Cache-Control"].count("no-store") == 1
    assert AccessRecord.objects.count() == before + 1
    for text in ("Hemoglobin", "14.0", "g/L", "Clots", SECRET, WHY, "Earlier result", "141.5"):
        assert text in main(form)
    saved = client.post(url, form.context["form"].initial)
    assert (saved.url, said(saved)) == (f"{LIST}?sort=test", ["Result marked reviewed."])
    assert "No results to review" in main(client.get(LIST))

    for person, reads in ((reviewer, True), (accessioner, False)):
        client.force_login(person)
        shown = main(client.get(case_url(order)))
        assert "Result reviewed" in shown and "Reviewed by" in shown
        assert "Corrects an earlier result" in shown and url_of(order) not in shown
        assert (SECRET in shown) == reads
    client.force_login(recorder)
    correcting = main(client.get(reverse("clinical:result", args=[order.part.case_id, order.pk])))
    assert "A correction needs a review of its own." in correcting


def test_a_correction_made_meanwhile_is_not_reviewed_unseen(
    client, recorder, reviewer, order, result
):
    client.force_login(reviewer)
    opened = client.get(url_of(order)).context["form"].initial
    record(recorder, order, Decimal(14), "None", SECRET, expected=1, why=WHY)
    for sent in (opened, {}, {"result": "x"}):
        answer = client.post(url_of(order), sent)
        assert answer.status_code == 200
        assert f'href="{url_of(order)}">Start from the latest result' in main(answer)
    assert reviews.CHANGED in main(client.post(url_of(order), opened))
    assert not ClinicalResultReview.objects.exists()
    form = client.get(url_of(order))
    assert "Start from the latest result" not in main(form)
    assert client.post(url_of(order), form.context["form"].initial).url == case_url(order)
    assert ClinicalResultReview.objects.get().result.sequence == 2


def test_who_opens_the_list_and_who_reviews(
    client, make_user, clinic, supervisor, recorder, reviewer, accessioner, order, result
):
    people = {
        "reviewer": (reviewer, True, True),
        "recorder": (recorder, True, False),
        "supervisor": (supervisor, True, False),
        "pathologist": (make_user("reader", "pathologist"), True, False),
        "accessioner": (accessioner, False, False),
        "billing": (make_user("biller", "billing"), False, False),
    }
    for name, (person, reads, may) in people.items():
        client.force_login(person)
        listed = client.get(LIST)
        assert listed.status_code == (200 if reads else 403), name
        if reads:
            assert (url_of(order) in main(listed)) == may, name
            assert ("To review" in main(listed)) != may, name
        assert (url_of(order) in main(client.get(case_url(order)))) == may, name
        assert client.get(url_of(order)).status_code == (200 if may else 403), name
        if not may:
            assert client.post(url_of(order), {"result": 1}).status_code == 403, name
    for person in (None, allow_review(make_user("portal-person", client=clinic))):
        client.logout()
        if person:
            client.force_login(person)
        for address in (url_of(order), LIST):
            assert client.get(address).status_code in (302, 403, 404)
    assert not ClinicalResultReview.objects.exists()


def test_what_takes_no_review_says_so(
    client, recorder, reviewer, accessioner, case, specimen, order, glucose, reason
):
    client.force_login(reviewer)
    (gone,) = place(accessioner, specimen, glucose)
    cancel(accessioner, gone)
    assert said(client.get(url_of(gone))) == [reviews.CANCELLED]
    answer = client.get(f"{url_of(order)}?from=list")
    assert (answer.url, said(answer)[-1]) == (LIST, reviews.NO_RESULT)
    record(recorder, order, Decimal(1), "None", "")
    client.force_login(allow_review(recorder))
    assert said(client.get(url_of(order)))[-1] == reviews.OWN
    client.force_login(reviewer)
    issue = raised(accessioner, case, reason, specimen)
    assert "On hold" in main(client.get(LIST)) and url_of(order) not in main(client.get(LIST))
    answer = client.post(url_of(order), {"result": 1})
    assert (answer.url, said(answer)[-1]) == (case_url(order), reviews.HELD)
    raised(accessioner, case, reason)
    decided(accessioner, issue, "reject", reviewed_material=True)
    # The hold that stays on the case is not why.
    assert "was rejected" in said(client.get(url_of(order)))[-1]
    assert url_of(order) not in main(client.get(case_url(order)))
    for send in (client.get, client.post):
        assert send(reverse("clinical:review", args=[case.pk, 10**9])).status_code == 404


def test_a_reviewer_with_nothing_to_review_sees_no_actions(
    client, reviewer, accessioner, order, result
):
    client.force_login(reviewer)
    assert ">Actions<" in main(client.get(case_url(order)))
    services.cancel_order(
        actor=accessioner, case_id=order.part.case_id, order_id=order.pk, reason=WHY, result=1
    )
    assert ">Actions<" not in main(client.get(case_url(order)))


def test_cancelling_an_order_says_that_its_result_was_reviewed(
    client, reviewer, accessioner, order, result
):
    client.force_login(accessioner)
    url = reverse("clinical:cancel", args=[order.part.case_id, order.pk])
    assert "Reviewed by" not in main(client.get(url))
    mark(reviewer, order)
    assert "Reviewed by" in main(client.get(url)) and SECRET not in main(client.get(url))


def test_the_recorder_sees_which_results_wait_for_someone_else(client, recorder, order, result):
    client.force_login(allow_review(recorder))
    assert "Recorded by you" in main(client.get(LIST))
    assert url_of(order) not in main(client.get(LIST))
    assert url_of(order) not in main(client.get(case_url(order)))


def test_the_list_filters_sorts_and_keeps_its_query_count(
    client, recorder, reviewer, accessioner, case, specimen, order, result, protein, glucose, reason
):
    client.force_login(reviewer)
    client.get(LIST)
    with CaptureQueriesContext(connection) as one:
        client.get(LIST)
    other = case.parts.get(designator="B")
    record(recorder, place(accessioner, specimen, glucose)[0], "Clear")
    record(recorder, place(accessioner, other, protein)[0], "Trace")
    raised(accessioner, case, reason, other)
    with CaptureQueriesContext(connection) as three:
        client.get(LIST)
    assert len(three) == len(one)

    def rows(**query):
        page = client.get(LIST, query).context["page_obj"]
        return [(row.label[-1], row.order.ordered["code"]) for row in page]

    assert rows(sort="test") == [("A", "CNT"), ("A", "GLU"), ("B", "PROT")]
    assert rows(sort="-specimen")[0] == ("B", "PROT")
    assert rows(q=f"{case.number}-B") == [("B", "PROT")] == rows(hold="yes")
    assert rows(q="glucose") == [("A", "GLU")] == rows(q="glu")
    assert len(rows(hold="no")) == 2
    assert len(rows(section=order.test.section_id)) == 3
    assert rows(section=10**9) == []
    assert rows(sort="recorded")[0] == ("A", "CNT")
    for sort in ("section", "priority", "received"):
        assert len(rows(sort=sort)) == 3


# --- What the database refuses ------------------------------------------------------------------


def test_the_database_takes_one_review_of_the_standing_result_by_someone_else(
    recorder, reviewer, accessioner, supervisor, case, order, result
):
    def add(of=result, by=reviewer, at=None):
        ClinicalResultReview.objects.create(
            result=of, reviewed_by=by, reviewed_at=at or timezone.now()
        )

    database_refuses("Someone other than", lambda: add(by=recorder))
    early = result.recorded_at - timedelta(seconds=1)
    database_refuses("the latest result of its order", lambda: add(at=early))
    latest = record(recorder, order, Decimal(14), "None", "", expected=1, why=WHY)
    database_refuses("the latest result of its order", lambda: add())
    add(latest)
    database_refuses("result_id", lambda: add(latest, supervisor))
    rows = ClinicalResultReview.objects.all()
    database_refuses("never changes", lambda: rows.update(reviewed_by=supervisor))
    database_refuses("never changes", lambda: rows._raw_delete("default"))
    last = record(recorder, order, Decimal(15), "None", "", expected=2, why=WHY)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    database_refuses("take no review", lambda: add(last))


def test_the_database_refuses_a_review_of_a_cancelled_orders_result(
    accessioner, reviewer, order, result
):
    services.cancel_order(
        actor=accessioner, case_id=order.part.case_id, order_id=order.pk, reason=WHY, result=1
    )
    database_refuses(
        "take no review",
        lambda: ClinicalResultReview.objects.create(result=result, reviewed_by=reviewer),
    )


def test_the_database_refuses_a_review_on_a_rejected_specimen(
    accessioner, reviewer, case, specimen, order, result, reason
):
    issue = raised(accessioner, case, reason, specimen)
    decided(accessioner, issue, "reject", reviewed_material=True)
    database_refuses(
        "take no review",
        lambda: ClinicalResultReview.objects.create(result=result, reviewed_by=reviewer),
    )


def test_the_rules_are_reversed_only_while_no_review_exists(reviewer, order, result):
    rules = import_module("clinical.migrations.0006_review_rules")
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(rules.REVERSE)
        cursor.execute(rules.CREATE)
    mark(reviewer, order)
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(rules.REVERSE)
    assert ClinicalResult.objects.count() == 1
