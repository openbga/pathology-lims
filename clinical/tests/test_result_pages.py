"""The list of clinical tests to perform, the result form, and results on the case's page. Synthetic
data only."""

from decimal import Decimal

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from clinical import results, services
from clinical.models import ClinicalOrder, ClinicalResult
from clinical.selectors import waiting_orders
from clinical.tests.conftest import allow_results
from clinical.tests.test_orders import WHY, cancel, place
from clinical.tests.test_pages import main
from clinical.tests.test_results import SECRET, record
from core.models import AccessRecord
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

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
    for text in ("Hemoglobin (g/L)", "at most 1 decimal place", "Clots", "Comment", "CNT"):
        assert text in form
    assert "Reason for correction" not in form and f'href="{WORK}"' in form

    wrong = client.post(f"{url}?from=list", posted(order, "14.15", "", SECRET))
    errors = wrong.context["form"].errors
    assert len(errors) == 2 and SECRET in main(wrong) and "14.15" in main(wrong)
    saved = client.post(f"{url}?from=list", posted(order, "14", "None", SECRET))
    assert (saved.status_code, saved.url, said(saved)) == (302, WORK, ["Result recorded."])
    assert "No tests to perform" in main(client.get(WORK))

    shown = main(client.get(page))
    for text in ("Result recorded", "14.0", "g/L", SECRET, "have not been reviewed", url):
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
    # Sent again it is refused again: only the order opened anew shows the other result.
    assert results.CHANGED in main(client.post(url_of(order), answer.context["form"].data))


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
