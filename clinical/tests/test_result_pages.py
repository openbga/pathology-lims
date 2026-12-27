"""The list of clinical tests to perform, the result form, and results on the case's page. Synthetic
data only."""

from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from clinical import results, services
from clinical.models import ClinicalOrder, ClinicalResult
from clinical.selectors import waiting_orders
from clinical.tests.conftest import allow_results
from clinical.tests.test_orders import WHY, cancel, place
from clinical.tests.test_pages import main
from clinical.tests.test_results import NO_RESULT, SECRET, record, without
from core.models import AccessRecord
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, raised

pytestmark = pytest.mark.django_db
WORK = "/clinical/to-perform/"


@pytest.fixture
def order(accessioner, specimen, count):
    return place(accessioner, specimen, count)[0]


def url_of(order):
    return reverse("clinical:result", args=[order.part.case_id, order.pk])


def posted(order, *values, expected=0, **more):
    names = [results.field_name(line) for line in order.ordered["fields"]]
    return {"expected": expected, **dict(zip(names, values, strict=True)), **more}


def said(response):
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_a_result_is_recorded_from_the_list_and_corrected_from_the_case(client, recorder, order):
    client.force_login(recorder)
    url, page = url_of(order), reverse("cases:detail", args=[order.part.case_id])
    listed = main(client.get(WORK))
    assert f"{order.part.case.number}-A" in listed and f"{url}?from=list" in listed
    form = main(client.get(f"{url}?from=list"))
    for text in ("Hemoglobin", ">g/L</span>", "at most 1 decimal place", "Clots", "CNT"):
        assert text in form
    # A phone's number keypad has no minus sign, and a result can be negative.
    assert "Hemoglobin (" not in form and "inputmode" not in form
    assert "Reason for correction" not in form and f'href="{WORK}"' in form

    wrong = client.post(f"{url}?from=list", posted(order, "14.15", "", SECRET))
    errors = wrong.context["form"].errors
    assert len(errors) == 2 and SECRET in main(wrong) and "14.15" in main(wrong)
    saved = client.post(f"{url}?from=list", posted(order, "14", "None", SECRET))
    assert (saved.status_code, saved.url, said(saved)) == (302, WORK, ["Result recorded."])
    assert "No tests to perform" in main(client.get(WORK))

    shown = main(client.get(page))
    for text in ("Result recorded", "14.0", "g/L", SECRET, "Results are not on a report", url):
        assert text in shown
    form = client.get(url)
    assert form.context["form"].initial["expected"] == 1
    assert 'value="14.0"' in main(form) and "Reason for correction" in main(form)
    fixed = posted(order, "141.0", "None", SECRET, expected=1)
    assert client.post(url, fixed).context["form"].errors.keys() == {"reason"}
    saved = client.post(url, {**fixed, "reason": WHY})
    assert (saved.url, said(saved)) == (page, ["Result corrected."])
    shown = main(client.get(page))
    for text in ("Result corrected", "Earlier result", "141.0", "14.0", WHY):
        assert text in shown


def test_a_colleagues_result_is_not_replaced_unseen(client, recorder, supervisor, order):
    client.force_login(recorder)
    record(allow_results(supervisor), order, Decimal(1), "None", "")
    answer = client.post(url_of(order), posted(order, "2", "None", SECRET))
    assert answer.status_code == 200 and results.CHANGED in main(answer)
    assert SECRET in main(answer) and ClinicalResult.objects.count() == 1
    # It stays the form it was, and sent again it is refused again: the order opens anew.
    assert "Record result of" in main(answer) and "Save correction" not in main(answer)
    assert f'href="{url_of(order)}">Start from the latest result' in main(answer)
    assert results.CHANGED in main(client.post(url_of(order), answer.context["form"].data))
    assert "Start from the latest result" not in main(client.get(url_of(order)))


@pytest.mark.parametrize(
    "typed", ["7_2", "1e2", pytest.param("9" * 20_000 + "x", id="long"), "7,2", "٧", "0x1", "."]
)
def test_a_number_is_read_as_a_person_writes_it(client, recorder, order, typed):
    client.force_login(recorder)
    answer = client.post(url_of(order), posted(order, typed, "None", ""))
    assert list(answer.context["form"].errors) == [results.field_name(order.ordered["fields"][0])]
    assert not ClinicalResult.objects.exists()


@pytest.mark.parametrize(
    ("typed", "shown"), [("-3.2", "-3.2"), (" +7. ", "7.0"), (".5", "0.5"), ("-0", "0.0")]
)
def test_plain_numbers_are_taken(client, recorder, order, typed, shown):
    client.force_login(recorder)
    client.post(url_of(order), posted(order, typed, "None", ""))
    assert f'value="{shown}"' in main(client.get(url_of(order)))


@pytest.mark.parametrize(
    ("typed", "words", "kept"),
    [("<5", "Less than 5.0", "&lt;5.0"), (" > 200.5 ", "More than 200.5", "&gt;200.5")],
)
def test_a_limit_is_typed_with_its_sign_and_shown_in_words(
    client, recorder, reviewer, order, typed, words, kept
):
    client.force_login(recorder)
    assert "Type &lt; or &gt; before a limit" in main(client.get(url_of(order)))
    assert said(client.post(url_of(order), posted(order, typed, "None", ""))) == [
        "Result recorded."
    ]
    assert f'value="{kept}"' in main(client.get(url_of(order)))
    review = reverse("clinical:review", args=[order.part.case_id, order.pk])
    page = reverse("cases:detail", args=[order.part.case_id])
    for person, address in ((recorder, page), (reviewer, page), (reviewer, review)):
        client.force_login(person)
        assert f"<strong>{words}</strong> g/L" in main(client.get(address))


@pytest.mark.parametrize("typed", ["<", "> ", "<<5", "<=5", "5<", "≤5", "<1.25", "<1e2"])
def test_a_limit_is_a_sign_and_a_plain_number(client, recorder, order, typed):
    client.force_login(recorder)
    answer = client.post(url_of(order), posted(order, typed, "None", ""))
    errors = answer.context["form"].errors
    assert list(errors) == [results.field_name(order.ordered["fields"][0])]
    signed = typed[0] in "<>≤" and typed != "<1.25"
    assert ("then the number, such as <5" in str(errors.as_data())) == signed
    assert not ClinicalResult.objects.exists()


def test_a_result_that_cannot_be_given_is_chosen_with_a_reason(
    client, recorder, reviewer, accessioner, order
):
    client.force_login(recorder)
    url, page = url_of(order), reverse("cases:detail", args=[order.part.case_id])
    number = results.field_name(order.ordered["fields"][0])
    missing = without(order, "HGB")
    # Neither half alone, and no value beside it. What was typed stays on the form.
    alone = client.post(url, posted(order, "", "None", "", not_given=missing["not_given"]))
    assert list(alone.context["form"].errors) == ["not_given_reason"]
    assert "selected" in str(alone.context["form"]["not_given"])
    alone = client.post(url, posted(order, "1", "None", "", not_given_reason=NO_RESULT))
    assert list(alone.context["form"].errors) == ["not_given_reason"]
    for typed in ("14", "<14", "<"):
        both = client.post(url, posted(order, typed, "None", "", **missing))
        assert list(both.context["form"].errors) == [number], typed
    for other in ("x", 10**9):
        wrong = client.post(url, posted(order, "1", "None", "", not_given=other))
        assert "not_given" in wrong.context["form"].errors
    assert not ClinicalResult.objects.exists()

    saved = client.post(url, posted(order, "", "None", SECRET, **missing))
    assert said(saved) == ["Result recorded."]
    review = reverse("clinical:review", args=[order.part.case_id, order.pk])
    for person, address in ((recorder, page), (reviewer, page), (reviewer, review)):
        client.force_login(person)
        shown = main(client.get(address))
        assert f"<strong>Cannot be given</strong>: {NO_RESULT}" in shown and "g/L" not in shown
    client.force_login(accessioner)  # reads that a result was recorded, not what it says
    shown = main(client.get(page))
    assert NO_RESULT not in shown and "can also say that none could be given" in shown

    # A correction starts from what was recorded, and can give the result after all.
    client.force_login(recorder)
    form = client.get(url).context["form"]
    assert (form["not_given"].value(), form["not_given_reason"].value()) == (
        missing["not_given"],
        NO_RESULT,
    )
    assert not form.fields[number].required
    same = posted(order, "", "None", SECRET, expected=1, reason=WHY, **missing)
    assert results.NO_CHANGE in main(client.post(url, same))
    given = posted(order, "141", "None", SECRET, expected=1, reason=WHY)
    assert said(client.post(url, given)) == ["Result corrected."]
    shown = main(client.get(page))
    assert "141.0" in shown and NO_RESULT in shown


def test_a_hold_raised_while_typing_keeps_what_was_typed(
    client, recorder, accessioner, case, specimen, order, reason
):
    client.force_login(recorder)
    issue = raised(accessioner, case, reason, specimen)
    answer = client.post(url_of(order), posted(order, "14.1", "None", SECRET))
    assert answer.status_code == 200
    assert results.HELD in main(answer) and SECRET in main(answer) and "14.1" in main(answer)
    assert not ClinicalResult.objects.exists()
    decided(accessioner, issue)
    saved = client.post(url_of(order), answer.context["form"].data)
    assert said(saved) == ["Result recorded."]


def test_the_list_keeps_its_filters_after_a_result(client, recorder, order):
    client.force_login(recorder)
    section = order.test.section_id
    listed = client.get(WORK, {"section": section, "sort": "test"})
    link = f"{url_of(order)}?from=list&amp;list=section%3D{section}%26sort%3Dtest"
    assert link in main(listed)
    url = link.replace("&amp;", "&") + "%26next%3Dhttps%3A%2F%2Fexample.org"
    assert f'href="{WORK}?section={section}&amp;sort=test"' in main(client.get(url))
    saved = client.post(url, posted(order, "1", "None", ""))
    assert saved.url == f"{WORK}?section={section}&sort=test"


def test_rejecting_a_specimen_asks_to_review_its_results(
    client, recorder, accessioner, case, specimen, order, glucose, reason
):
    (gone,) = place(accessioner, specimen, glucose)
    results.record_result(
        actor=recorder,
        case_id=case.pk,
        order_id=gone.pk,
        expected=0,
        values={gone.ordered["fields"][0]["id"]: "Clear"},
    )
    services.cancel_order(
        actor=accessioner, case_id=case.pk, order_id=gone.pk, reason=WHY, result=1
    )
    first = record(recorder, order, Decimal(141), "None", SECRET)
    issue = raised(accessioner, case, reason, specimen)
    client.force_login(accessioner)
    url = reverse("requisitions:decide", args=[case.pk, issue.pk])
    page = main(client.get(url))
    # One open order has a result: the cancelled one asks for nothing.
    assert "Tests with a result" in page and "I checked which tests above have a result" in page
    assert client.get(url).context["affected"][0].results == 1
    assert "Grossing" not in page and SECRET not in page
    old = deciding(accessioner, issue, "reject", reviewed_material=True)
    record(recorder, order, Decimal(14), "None", SECRET, expected=first.sequence, why=WHY)
    with pytest.raises(ValidationError, match="out of date"):
        decide(**old)
    with pytest.raises(ValidationError, match="Check which tests have a result"):
        decided(accessioner, issue, "reject")
    decided(accessioner, issue, "reject", reviewed_material=True)


def test_reasons_and_earlier_results_are_for_those_who_read_results(
    client, recorder, accessioner, order
):
    record(recorder, order, Decimal(141), "None", "First comment")
    record(recorder, order, Decimal(14), "None", SECRET, expected=1, why=WHY)
    page = reverse("cases:detail", args=[order.part.case_id])
    for person, reads in ((recorder, True), (accessioner, False)):
        client.force_login(person)
        shown = main(client.get(page))
        assert "Result corrected" in shown
        for text in (WHY, "Earlier result", "First comment", "141.0", SECRET):
            assert (text in shown) == reads, text


def test_the_panel_reads_the_same_number_of_queries_whatever_was_recorded(
    client, recorder, accessioner, case, order, protein
):
    client.force_login(recorder)
    page = reverse("cases:detail", args=[case.pk])
    record(recorder, order, Decimal(1), "None", "")
    client.get(page)
    with CaptureQueriesContext(connection) as one:
        client.get(page)
    record(recorder, order, Decimal(2), "None", "", expected=1, why=WHY)
    for letter in "AB":
        (other,) = place(accessioner, case.parts.get(designator=letter), protein)
        results.record_result(
            actor=recorder,
            case_id=case.pk,
            order_id=other.pk,
            expected=0,
            values={other.ordered["fields"][0]["id"]: "Trace"},
        )
    with CaptureQueriesContext(connection) as four:
        client.get(page)
    assert len(four) == len(one)


def test_who_reads_a_result_and_who_records_one(
    client, make_user, clinic, supervisor, recorder, accessioner, order
):
    record(recorder, order, Decimal(141), "None", SECRET)
    page, url = reverse("cases:detail", args=[order.part.case_id]), url_of(order)
    people = {
        "recorder": (recorder, True, True),
        "supervisor": (supervisor, True, False),
        "pathologist": (make_user("reader", "pathologist"), True, False),
        "accessioner": (accessioner, False, False),
        "billing": (make_user("biller", "billing"), False, False),
        "histotechnologist": (make_user("cutter", "histotechnologist"), False, False),
    }
    for name, (person, reads, records) in people.items():
        client.force_login(person)
        shown = main(client.get(page))
        assert "Result recorded" in shown, name
        assert (SECRET in shown, "141.0" in shown) == (reads, reads), name
        assert (url in shown) == records, name
        assert client.get(url).status_code == (200 if records else 403), name
        assert client.get(WORK).status_code == (200 if reads else 403), name
        if not records:
            sent = posted(order, "2", "None", "", expected=1, reason=WHY)
            assert client.post(url, sent).status_code == 403, name
    for person in (None, allow_results(make_user("portal-person", client=clinic))):
        client.logout()
        if person:
            client.force_login(person)
        for address in (url, WORK):
            assert client.get(address).status_code in (302, 403, 404)
    assert ClinicalResult.objects.count() == 1


def test_the_menu_shows_the_list_to_those_who_use_it(client, make_user, recorder, supervisor):
    for person, shown in ((recorder, True), (supervisor, True), (make_user("b", "billing"), False)):
        client.force_login(person)
        assert (f'href="{WORK}"' in client.get("/").content.decode()) == shown


def test_what_takes_no_result_says_so(
    client, recorder, accessioner, case, specimen, order, glucose, accession_args, reason
):
    client.force_login(recorder)
    page = reverse("cases:detail", args=[case.pk])
    issue = raised(accessioner, case, reason, specimen)
    listed = main(client.get(WORK))
    assert "On hold" in listed and url_of(order) not in listed
    held = client.get(url_of(order))
    assert (held.url, said(held)) == (page, [results.HELD])
    (gone,) = place(accessioner, specimen, glucose)
    cancel(accessioner, gone)
    assert client.get(f"{url_of(gone)}?from=list").url == WORK
    decided(accessioner, issue, "reject")
    assert "was rejected" in said(client.get(url_of(order)))[-1]
    assert url_of(order) not in main(client.get(page))
    assert client.get(reverse("clinical:result", args=[case.pk, 10**9])).status_code == 404
    assert client.post(reverse("clinical:result", args=[case.pk, 10**9])).status_code == 404


def test_the_form_notes_the_reading_of_the_case(client, recorder, order):
    client.force_login(recorder)
    before = AccessRecord.objects.count()
    assert client.get(url_of(order)).headers["Cache-Control"].count("no-store") == 1
    assert AccessRecord.objects.count() == before + 1


def test_cancelling_an_order_names_its_result(client, recorder, accessioner, order):
    client.force_login(accessioner)
    url = reverse("clinical:cancel", args=[order.part.case_id, order.pk])
    opened = client.get(url).context["form"].initial
    record(recorder, order, Decimal(1), "None", SECRET)
    late = client.post(url, {**opened, "reason": WHY})
    assert services.RESULT_RECORDED in main(late)
    form = client.get(url)
    assert "stays with the cancelled order" in main(form) and SECRET not in main(form)
    client.post(url, {**form.context["form"].initial, "reason": WHY})
    assert ClinicalOrder.objects.get().cancelled_at is not None
    client.force_login(recorder)
    shown = main(client.get(reverse("cases:detail", args=[order.part.case_id])))
    assert SECRET in shown and "Cancelled" in shown and url_of(order) not in shown


def test_the_list_filters_sorts_and_keeps_its_query_count(
    client, recorder, accessioner, case, specimen, order, protein, glucose, reason
):
    client.force_login(recorder)
    client.get(WORK)
    with CaptureQueriesContext(connection) as one:
        client.get(WORK)
    place(accessioner, specimen, glucose)
    other = case.parts.get(designator="B")
    place(accessioner, other, protein)
    raised(accessioner, case, reason, other)
    with CaptureQueriesContext(connection) as three:
        client.get(WORK)
    assert len(three) == len(one)

    def rows(**query):
        page = client.get(WORK, query).context["page_obj"]
        return [(row.label[-1], row.ordered["code"]) for row in page]

    assert rows(sort="test") == [("A", "CNT"), ("A", "GLU"), ("B", "PROT")]
    assert rows(sort="-specimen")[0] == ("B", "PROT")
    assert rows(q=f"{case.number}-B") == [("B", "PROT")] == rows(hold="yes")
    assert rows(q="glucose") == [("A", "GLU")] == rows(q="glu")
    assert len(rows(hold="no")) == 2
    assert len(rows(section=order.test.section_id)) == 3
    assert rows(section=10**9) == []
    for sort in ("section", "priority", "received", "ordered"):
        assert len(rows(sort=sort)) == 3
    assert waiting_orders(recorder).count() == 3
