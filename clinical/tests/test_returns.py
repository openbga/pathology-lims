"""Returning a clinical result to be checked again, and answering it with a correction or a
confirmation: who may, what is refused, stale pages, the two lists, what each reader sees, and what
the database refuses whatever writes it. Synthetic data only."""

from datetime import timedelta
from decimal import Decimal
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.tests import issued
from clinical import results, reviews, services
from clinical.models import ClinicalResult, ClinicalResultReturn, ClinicalResultReview
from clinical.selectors import results_to_review, waiting_orders
from clinical.tests.conftest import allow_results, allow_review
from clinical.tests.test_orders import WHY, database_refuses, place, refused
from clinical.tests.test_pages import main
from clinical.tests.test_result_pages import posted, said
from clinical.tests.test_results import SECRET, record
from clinical.tests.test_reviews import case_url, mark
from core.models import AccessRecord, AuditEvent
from histology.status import READY_FOR_REVIEW
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db
DOUBT = "Invented: 141.5 does not agree with the slide."
STANDS = "Invented: the tube was measured again and gave the same."
TO_REVIEW, WORK = "/clinical/to-review/", "/clinical/to-perform/"


def send_back(actor, order, result=1, steps=0, why=DOUBT):
    return reviews.return_result(
        actor=actor,
        case_id=order.part.case_id,
        order_id=order.pk,
        result=result,
        steps=steps,
        reason=why,
    )


def confirm(actor, order, result=1, steps=1, why=STANDS):
    return results.confirm_result(
        actor=actor,
        case_id=order.part.case_id,
        order_id=order.pk,
        result=result,
        steps=steps,
        reason=why,
    )


def look(actor, order, result=1, steps=0):
    """Review the result as the page showed it."""
    return reviews.review_result(
        actor=actor, case_id=order.part.case_id, order_id=order.pk, result=result, steps=steps
    )


def correct(actor, order, value=14, expected=1, steps=0):
    return record(actor, order, Decimal(value), "None", "", expected=expected, why=WHY, steps=steps)


def url_of(route, order):
    return reverse(f"clinical:{route}", args=[order.part.case_id, order.pk])


def waits(user):
    """(orders to answer, results to review) by id."""
    return (
        [row.pk for row in waiting_orders(user) if row.returned_at],
        [row.pk for row in results_to_review(user)],
    )


@pytest.fixture
def order(accessioner, specimen, count):
    return place(accessioner, specimen, count)[0]


@pytest.fixture
def result(recorder, order):
    return record(recorder, order, Decimal("141.5"), "None", SECRET)


@pytest.fixture
def second_reviewer(make_user):
    return allow_review(make_user("second-reviewer", "pathologist"))


@pytest.fixture
def both(make_user):
    """One person the laboratory named to record and to review."""
    return allow_review(allow_results(make_user("both", "histotechnologist")))


# --- Returning ----------------------------------------------------------------------------------


def test_a_returned_result_waits_for_an_answer_and_not_for_a_review(
    recorder, reviewer, second_reviewer, order, result
):
    assert waits(reviewer) == ([], [result.pk])
    returned = send_back(reviewer, order)
    assert (returned.result, returned.returned_by, returned.reason) == (result, reviewer, DOUBT)
    assert returned.returned_at >= result.recorded_at and returned.confirmed_at is None
    event = AuditEvent.objects.get(action="clinical_result.returned")
    assert (event.actor, event.object_id, event.reason) == (reviewer, str(result.pk), DOUBT)
    assert event.after == {
        "case": order.part.case_id,
        "specimen": "A",
        "test": "CNT",
        "test_version": order.test_version.sequence,
        "order": order.pk,
        "result": 1,
    }
    assert waits(reviewer) == ([order.pk], [])
    for person in (reviewer, second_reviewer):
        refused(reviews.RETURNED, look, person, order, 1, 1)
        refused(reviews.RETURNED, send_back, person, order, 1, 1)
    assert not ClinicalResultReview.objects.exists()


def test_a_confirmed_result_is_reviewed_and_can_be_returned_again(
    recorder, reviewer, second_reviewer, both, order, result
):
    send_back(reviewer, order)
    answer = confirm(both, order)
    assert (answer.confirmed_by, answer.confirm_reason) == (both, STANDS)
    assert answer.confirmed_at >= answer.returned_at
    event = AuditEvent.objects.get(action="clinical_result.confirmed")
    assert (event.actor, event.object_id, event.reason) == (both, str(result.pk), STANDS)
    assert SECRET not in str(event.after) and "141.5" not in str(event.after)
    assert waits(reviewer) == ([], [result.pk])
    assert ClinicalResult.objects.count() == 1

    # Whoever recorded or confirmed it neither reviews nor returns it.
    for act in (look, send_back):
        refused(reviews.CONFIRMED, act, both, order, 1, 2)
        refused(reviews.OWN, act, allow_review(recorder), order, 1, 2)
    send_back(second_reviewer, order, steps=2)
    assert waits(reviewer) == ([order.pk], [])
    confirm(recorder, order, steps=3)
    refused(reviews.CONFIRMED, look, both, order, 1, 4)
    assert look(reviewer, order, steps=4).reviewed_by == reviewer  # who returned it first
    assert waits(reviewer) == ([], [])
    refused(reviews.REVIEWED, send_back, second_reviewer, order, 1, 4)


def test_a_correction_answers_a_return(recorder, reviewer, both, order, result):
    send_back(both, order)
    refused(results.OWN_RETURN, confirm, both, order)
    latest = correct(both, order, steps=1)  # who returned it can correct it
    assert waits(reviewer) == ([], [latest.pk])
    refused(reviews.OWN, look, both, order, 2)
    assert look(reviewer, order, 2)
    refused(results.NOT_RETURNED, confirm, recorder, order, 2, 0)
    assert ClinicalResultReturn.objects.get().confirmed_at is None


def test_who_returned_a_result_reviews_its_correction(recorder, reviewer, order, result):
    send_back(reviewer, order)
    correct(recorder, order, steps=1)
    assert look(reviewer, order, 2).result.sequence == 2


def test_only_the_people_the_laboratory_names_return_and_confirm(
    make_user, accessioner, supervisor, recorder, reviewer, clinic, order, result
):
    admin = make_user("every-role", "admin")
    portal = allow_results(allow_review(make_user("portal-person", client=clinic)))
    for person in (accessioner, supervisor, recorder, admin, portal):
        with pytest.raises(PermissionDenied):
            send_back(person, order)
    send_back(reviewer, order)
    for person in (accessioner, supervisor, reviewer, admin, portal):
        with pytest.raises(PermissionDenied):
            confirm(person, order)
    assert confirm(recorder, order)


@pytest.mark.parametrize("why", ["", "  \n", "x" * 1001])
def test_a_return_and_a_confirmation_need_a_reason(recorder, reviewer, order, result, why):
    for act, person in ((send_back, reviewer), (confirm, recorder)):
        with pytest.raises(ValidationError) as caught, transaction.atomic():
            act(person, order, why=why)
        assert list(caught.value.message_dict) == ["reason"]
        if act is send_back:
            send_back(reviewer, order)


def test_nobody_acts_on_what_they_have_not_seen(
    recorder, reviewer, second_reviewer, both, order, result
):
    for seen in (None, "1", 2):
        refused(reviews.CORRECTED, send_back, reviewer, order, seen)
    send_back(reviewer, order)
    refused(results.MOVED, look, second_reviewer, order)
    refused(results.MOVED, send_back, second_reviewer, order)
    refused(results.MOVED, correct, recorder, order)  # it was returned meanwhile
    refused(results.CORRECTED, confirm, recorder, order, 2)
    refused(results.MOVED, confirm, recorder, order, 1, 0)
    confirm(both, order)
    refused(results.MOVED, correct, recorder, order, 14, 1, 1)  # it was confirmed meanwhile
    refused(results.MOVED, confirm, recorder, order)
    refused(results.MOVED, look, second_reviewer, order, 1, 1)
    correct(recorder, order, steps=2)
    refused(reviews.CHANGED, look, second_reviewer, order, 1, 2)
    refused(reviews.CORRECTED, send_back, second_reviewer, order, 1, 2)
    assert ClinicalResultReturn.objects.count() == 1


def test_a_hold_stops_the_review_and_not_a_return_or_its_answer(
    client, recorder, reviewer, accessioner, case, order, result, reason
):
    raised(accessioner, case, reason)
    refused(reviews.HELD, look, reviewer, order)
    client.force_login(reviewer)
    listed = main(client.get(TO_REVIEW))
    assert "On hold" in listed and f"{url_of('return', order)}?from=list" in listed
    assert url_of("review", order) not in listed
    shown = main(client.get(case_url(order)))
    assert url_of("return", order) in shown and url_of("review", order) not in shown
    assert client.get(url_of("return", order)).status_code == 200
    send_back(reviewer, order)
    client.force_login(recorder)
    listed = main(client.get(WORK))
    assert "On hold" in listed and "Returned" in listed and url_of("result", order) in listed
    assert client.get(url_of("confirm", order)).status_code == 200
    confirm(recorder, order)
    refused(reviews.HELD, look, reviewer, order, 1, 2)
    send_back(reviewer, order, steps=2)
    assert correct(recorder, order, steps=3)


@pytest.mark.parametrize("ending", ["cancel", "reject", "cancel case"])
def test_what_takes_no_return_and_no_confirmation(
    client, recorder, reviewer, accessioner, supervisor, case, specimen, order, result, reason,
    glucose, ending,
):  # fmt: skip
    other = place(accessioner, specimen, glucose)[0]
    refused(reviews.NO_RESULT, send_back, reviewer, other, 0)
    refused(results.NOT_RETURNED, confirm, recorder, other, 0, 0)
    refused(results.NOT_RETURNED, confirm, recorder, order, 1, 0)
    waiting = record(recorder, other, "Clear")
    send_back(reviewer, other)
    message = {"reject": "A rejected part takes no new work.", "cancel case": "This case is closed"}
    if ending == "cancel":
        for row in (order, other):
            services.cancel_order(
                actor=accessioner, case_id=case.pk, order_id=row.pk, reason=WHY, result=1
            )
    elif ending == "reject":
        issue = raised(accessioner, case, reason, specimen)
        decided(accessioner, issue, "reject", reviewed_material=True)
    else:
        issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    assert waits(reviewer) == ([], [])
    refused(message.get(ending, reviews.CANCELLED), send_back, reviewer, order)
    refused(message.get(ending, results.CANCELLED), confirm, recorder, other)
    database_refuses(
        "take no return",
        lambda: ClinicalResultReturn.objects.create(
            result=result, returned_by=reviewer, reason=DOUBT
        ),
    )
    database_refuses(
        "take no return",
        lambda: ClinicalResultReturn.objects.filter(result=waiting).update(
            confirmed_at=timezone.now(), confirmed_by=recorder, confirm_reason=STANDS
        ),
    )
    for person, route, row in ((reviewer, "return", order), (recorder, "confirm", other)):
        client.force_login(person)
        if ending != "cancel case":
            assert client.get(case_url(order)).status_code == 200
            assert url_of(route, row) not in main(client.get(case_url(order)))
        assert client.get(url_of(route, row)).status_code in (302, 404)


def test_an_unsigned_case_waits_while_a_result_is_returned(
    recorder, reviewer, both, accessioner, case, order, result, protein
):
    other = case.parts.get(designator="B")
    record(recorder, place(accessioner, other, protein)[0], "Trace")
    mark(reviewer, other.clinical_orders.get())

    def status():
        from cases.selectors import case_facts

        return case_facts(accessioner, case.pk, clinical=True).status

    send_back(reviewer, order)
    assert status() == "accessioned"
    confirm(both, order)
    assert status() == "accessioned"
    look(reviewer, order, steps=2)
    assert status() == READY_FOR_REVIEW
    assert Case.objects.get(pk=case.pk).cancelled_at is None


# --- The lists and the forms --------------------------------------------------------------------


def test_a_result_is_returned_from_the_review_and_confirmed_from_the_list(
    client, recorder, reviewer, accessioner, order, result
):
    client.force_login(reviewer)
    query = "?from=list&list=sort%3Dtest"
    page = main(client.get(url_of("review", order) + query))
    link = url_of("return", order) + query.replace("&", "&amp;")
    assert f'href="{link}"' in page
    before = AccessRecord.objects.count()
    form = client.get(url_of("return", order) + query)
    assert form.headers["Cache-Control"].count("no-store") == 1
    assert AccessRecord.objects.count() == before + 1
    for text in ("Hemoglobin", "141.5", SECRET, "Reason for returning", "patient&#x27;s name"):
        assert text in main(form)
    shown = form.context["form"].initial
    empty = client.post(url_of("return", order) + query, shown)
    assert list(empty.context["form"].errors) == ["reason"]
    saved = client.post(url_of("return", order) + query, {**shown, "reason": DOUBT})
    assert saved.url == f"{TO_REVIEW}?sort=test"
    assert said(saved) == ["Result returned. It waits in Clinical tests to perform until someone "
                           "answers."]  # fmt: skip
    assert "No results to review" in main(client.get(TO_REVIEW))

    client.force_login(recorder)
    listed = main(client.get(WORK, {"returned": "yes", "sort": "test"}))
    assert "Returned" in listed and "Answer return" in listed and DOUBT not in listed
    query = "?from=list&list=returned%3Dyes%26sort%3Dtest"
    assert (url_of("result", order) + query).replace("&", "&amp;") in listed
    form = main(client.get(url_of("result", order) + query))
    assert DOUBT in form and "Save correction" in form
    assert f'href="{(url_of("confirm", order) + query).replace("&", "&amp;")}"' in form
    form = client.get(url_of("confirm", order) + query)
    assert DOUBT in main(form) and "141.5" in main(form)
    sent = {**form.context["form"].initial, "reason": STANDS}
    saved = client.post(url_of("confirm", order) + query, sent)
    assert saved.url == f"{WORK}?returned=yes&sort=test"
    assert said(saved) == ["Result confirmed. It waits for its review again."]

    client.force_login(reviewer)
    page = client.get(url_of("review", order))
    assert DOUBT in main(page) and STANDS in main(page)
    saved = client.post(url_of("review", order), page.context["form"].initial)
    assert said(saved) == ["Result marked reviewed."]


def test_each_reader_of_the_case_sees_what_they_may_of_a_return(
    client, recorder, reviewer, accessioner, order, result
):
    readers = ((recorder, True), (reviewer, True), (accessioner, False))

    def expect(*texts, absent=()):
        for person, reads in readers:
            client.force_login(person)
            shown = main(client.get(case_url(order)))
            for text in texts:
                assert text in shown, (person, text)
            for text in absent:
                assert text not in shown, (person, text)
            assert (DOUBT in shown) == reads, person
            assert (STANDS in shown) == (reads and "Confirmed unchanged by" in texts), person

    send_back(reviewer, order)
    expect("Result returned", "Returned by reviewer", absent=("Confirmed unchanged by",))
    client.force_login(recorder)
    assert "Answer return" in main(client.get(case_url(order)))
    confirm(recorder, order)
    expect("Result recorded", "Returned by reviewer", "Confirmed unchanged by", "recorder")
    send_back(reviewer, order, steps=2)
    correct(recorder, order, steps=3)
    expect(
        "Result corrected",
        "Returned by reviewer",
        "Confirmed unchanged by",
        "Answered with a correction by recorder",
        absent=("Result returned",),
    )
    client.force_login(reviewer)
    page = main(client.get(url_of("review", order)))
    assert "Earlier result" in page and DOUBT in page and "Answered with a correction" in page


def test_who_opens_the_forms(
    client, make_user, clinic, supervisor, recorder, reviewer, both, accessioner, order, result
):
    people = {
        "reviewer": (reviewer, True, False),
        "recorder": (recorder, False, True),
        "both": (both, True, True),
        "supervisor": (supervisor, False, False),
        "accessioner": (accessioner, False, False),
    }

    def opened(route, may, name):
        answer = client.get(url_of(route, order))
        assert answer.status_code == (200 if may else 403), (name, route)
        if not may:
            sent = {"result": 1, "steps": 0, "reason": WHY}
            assert client.post(url_of(route, order), sent).status_code == 403, (name, route)

    for name, (person, returns, _confirms) in people.items():
        client.force_login(person)
        opened("return", returns, name)
    send_back(reviewer, order)
    for name, (person, _returns, confirms) in people.items():
        client.force_login(person)
        opened("confirm", confirms, name)
    portal = allow_results(allow_review(make_user("portal-person", client=clinic)))
    for person in (None, portal):
        client.logout()
        if person:
            client.force_login(person)
        for route in ("return", "confirm"):
            assert client.get(url_of(route, order)).status_code in (302, 403, 404)
    client.force_login(both)
    for route in ("return", "confirm"):
        missing = reverse(f"clinical:{route}", args=[order.part.case_id, 10**9])
        for send in (client.get, client.post):
            assert send(missing).status_code == 404


def test_whoever_returned_a_result_is_offered_its_correction_only(client, both, order, result):
    send_back(both, order)
    client.force_login(both)
    form = main(client.get(url_of("result", order)))
    assert DOUBT in form and url_of("confirm", order) not in form
    assert "someone else confirms it" in form
    answer = client.get(url_of("confirm", order))
    assert (answer.url, said(answer)) == (case_url(order), [results.OWN_RETURN])


def test_whoever_confirmed_a_result_sees_that_someone_else_reviews_it(
    client, reviewer, both, order, result
):
    send_back(reviewer, order)
    confirm(both, order)
    client.force_login(both)
    listed = main(client.get(TO_REVIEW))
    assert "Confirmed by you" in listed and url_of("review", order) not in listed
    assert url_of("review", order) not in main(client.get(case_url(order)))
    assert said(client.get(url_of("review", order)))[-1] == reviews.CONFIRMED
    client.force_login(reviewer)
    assert url_of("review", order) in main(client.get(TO_REVIEW))


def test_a_stale_page_is_refused_keeps_the_reason_and_links_to_the_latest_state(
    client, recorder, reviewer, second_reviewer, both, order, result
):
    """One page of each kind is opened, the result changes, and the page is sent."""
    client.force_login(second_reviewer)
    review = client.get(url_of("review", order)).context["form"].initial
    returning = client.get(url_of("return", order)).context["form"].initial
    client.force_login(recorder)
    correcting = posted(order, "14", "None", SECRET, expected=1, steps=0, reason=WHY)
    send_back(reviewer, order)

    # Returned meanwhile: nothing is left to do but look at the case.
    client.force_login(second_reviewer)
    to_case = f'href="{case_url(order)}">Start from the latest result'
    for route, sent in (("review", review), ("return", {**returning, "reason": "Kept words"})):
        answer = client.post(url_of(route, order), sent)
        assert answer.status_code == 200 and results.MOVED in main(answer)
        assert to_case in main(answer) and DOUBT in main(answer)
        assert ("Kept words" in main(answer)) == (route == "return")
    # A correction is typed over again from the form that shows the reason.
    client.force_login(recorder)
    answer = client.post(url_of("result", order), correcting)
    assert results.MOVED in main(answer) and DOUBT in main(answer) and SECRET in main(answer)
    assert f'href="{url_of("result", order)}">Start from the latest result' in main(answer)
    assert results.MOVED in main(client.post(url_of("result", order), answer.context["form"].data))

    # Confirmed meanwhile: a second confirmation has nothing to answer.
    confirming = client.get(url_of("confirm", order)).context["form"].initial
    confirm(both, order)
    answer = client.post(url_of("confirm", order), {**confirming, "reason": "Kept words"})
    assert results.MOVED in main(answer) and "Kept words" in main(answer)
    assert to_case in main(answer)
    client.force_login(second_reviewer)
    answer = client.post(url_of("review", order), review)
    assert results.MOVED in main(answer) and STANDS in main(answer)
    assert f'href="{url_of("review", order)}">Start from the latest result' in main(answer)

    # Reviewed meanwhile, with the page opened after the confirmation.
    returning = client.get(url_of("return", order)).context["form"].initial
    look(reviewer, order, steps=2)
    answer = client.post(url_of("return", order), {**returning, "reason": "Kept words"})
    assert reviews.REVIEWED in main(answer) and to_case in main(answer)
    assert "Kept words" in main(answer)
    assert ClinicalResultReturn.objects.count() == 1 and ClinicalResult.objects.count() == 1


@pytest.mark.parametrize("route", ["review", "return", "confirm"])
def test_a_form_sent_for_an_order_without_a_result_goes_back_and_says_why(
    client, reviewer, recorder, accessioner, specimen, glucose, route
):
    other = place(accessioner, specimen, glucose)[0]
    client.force_login(recorder if route == "confirm" else reviewer)
    answer = client.post(url_of(route, other), {"result": 1, "steps": 0, "reason": WHY})
    assert answer.status_code == 302
    assert said(answer)[-1] in (reviews.NO_RESULT, results.NOT_RETURNED)
    assert not ClinicalResultReturn.objects.exists()


def test_the_list_of_tests_to_perform_filters_returned_results_with_few_queries(
    client, recorder, reviewer, accessioner, case, specimen, order, result, glucose, protein, reason
):
    client.force_login(recorder)
    place(accessioner, specimen, glucose)
    client.get(WORK)
    with CaptureQueriesContext(connection) as one:
        client.get(WORK)
    send_back(reviewer, order)
    other = case.parts.get(designator="B")
    trace = place(accessioner, other, protein)[0]
    record(recorder, trace, "Trace")
    send_back(reviewer, trace)
    raised(accessioner, case, reason, other)
    with CaptureQueriesContext(connection) as three:
        client.get(WORK)
    assert len(three) == len(one)

    def rows(**query):
        page = client.get(WORK, query).context["page_obj"]
        return sorted(row.ordered["code"] for row in page)

    assert rows() == ["CNT", "GLU", "PROT"]
    assert rows(returned="yes") == ["CNT", "PROT"]
    assert rows(returned="no") == ["GLU"]
    assert rows(returned="yes", hold="yes") == ["PROT"]
    assert rows(returned="other") == []


# --- What the database refuses ------------------------------------------------------------------


def test_the_database_keeps_the_rules_of_a_return(
    recorder, reviewer, second_reviewer, both, supervisor, order, result
):
    def add(of=result, by=reviewer, **fields):
        return ClinicalResultReturn.objects.create(
            **{"result": of, "returned_by": by, "reason": DOUBT, **fields}
        )

    def answer(row, by=both, **fields):
        details = {"confirmed_at": timezone.now(), "confirmed_by": by, "confirm_reason": STANDS}
        return ClinicalResultReturn.objects.filter(pk=row.pk).update(**{**details, **fields})

    now = timezone.now()
    early = result.recorded_at - timedelta(seconds=1)
    database_refuses("neither recorded nor confirmed", lambda: add(by=recorder))
    database_refuses("after it was recorded", lambda: add(returned_at=early))
    database_refuses("clinical_return_reason", lambda: add(reason=" "))
    database_refuses(
        "before anyone confirms",
        lambda: add(confirmed_at=now, confirmed_by=both, confirm_reason=STANDS),
    )
    row = add()
    database_refuses("clinical_return_one_waiting", lambda: add(by=second_reviewer))
    database_refuses(
        "takes no review until",
        lambda: ClinicalResultReview.objects.create(result=result, reviewed_by=second_reviewer),
    )
    database_refuses("clinical_return_confirmed_by_another", lambda: answer(row, reviewer))
    database_refuses("clinical_return_confirmed_whole", lambda: answer(row, confirm_reason=""))
    database_refuses("clinical_return_confirmed_whole", lambda: answer(row, confirmed_at=early))
    rows = ClinicalResultReturn.objects.all()
    database_refuses("never changes", lambda: answer(row, reason="Another"))
    database_refuses("never changes", lambda: rows.update(returned_by=supervisor))
    assert answer(row) == 1
    database_refuses("never changes", lambda: answer(row, second_reviewer))
    database_refuses("never deleted", lambda: rows._raw_delete("default"))

    database_refuses("neither recorded nor confirmed", lambda: add(by=both))
    row.refresh_from_db()
    before = row.confirmed_at - timedelta(microseconds=1)
    database_refuses("last confirmed", lambda: add(returned_at=before))
    for by, at in ((both, timezone.now()), (reviewer, before)):
        database_refuses(
            "the person who confirmed",
            lambda by=by, at=at: ClinicalResultReview.objects.create(
                result=result, reviewed_by=by, reviewed_at=at
            ),
        )
    again = add(by=second_reviewer)
    latest = correct(recorder, order, steps=3)
    database_refuses("Only the latest result", lambda: answer(again))
    database_refuses("Only the latest result", lambda: add())
    look(reviewer, order, 2)
    database_refuses("is corrected, not returned", lambda: add(latest, second_reviewer))


def test_the_rules_are_reversed_only_while_no_return_exists(reviewer, recorder, order, result):
    rules = import_module("clinical.migrations.0010_return_rules")
    earlier = import_module("clinical.migrations.0006_review_rules")
    body = "SELECT prosrc FROM pg_proc WHERE proname = 'clinical_review_is_kept'"
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(rules.REVERSE)
        cursor.execute(body)
        assert cursor.fetchone()[0] in earlier.CREATE
        cursor.execute(rules.CREATE)
        cursor.execute(body)
        assert "clinical_clinicalresultreturn" in cursor.fetchone()[0]
    send_back(reviewer, order)
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(rules.REVERSE)
    assert ClinicalResultReturn.objects.count() == 1
