"""The outage pages: who opens them, what they show, and that they name no patient."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_zone
from cases.models import Case
from core.models import AccessRecord
from outages import selectors, services
from outages.models import Outage, Outcome, PaperReceipt

pytestmark = pytest.mark.django_db
PATIENT = ("Zzcasefamily", "Qqcasegiven", "1970-03-15")


def url(name, row=None):
    return reverse(f"outages:{name}", args=[row.pk] if row is not None else [])


def text(response):
    assert response.status_code == 200, response.status_code
    return response.content.decode()


def local(moment):
    return timezone.localtime(moment, laboratory_zone()).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture
def entry(histotechnologist, start):
    def build(**changes):
        return {
            "number": "T-001",
            "received_by": histotechnologist.pk,
            "received_at": local(start + timedelta(hours=1)),
            "case_number": "",
            **changes,
        }

    return build


def test_who_opens_the_pages(client, outage, enter, make_user, clinic, histotechnologist):
    receipt = enter()
    pages = [url("list"), url("open"), url("outage", outage), url("receipt", receipt)]
    pages += [url("receipt-enter", outage), url("receipt-match", receipt)]
    pages += [url("receipt-accession", receipt)]
    for user in (histotechnologist, make_user("portal", client=clinic)):
        client.force_login(user)
        assert {client.get(page).status_code for page in pages} == {403}
    client.logout()
    assert {client.get(page).status_code for page in pages} == {302}


def test_only_a_supervisor_is_offered_and_opens_the_resolving_actions(
    client, outage, enter, accessioner, supervisor, case
):
    receipt = enter("T-1", case_number=case.number)
    enter("T-2", case_number=case.number)
    actions = [url("receipt-confirm", receipt), url("receipt-without-case", receipt)]
    client.force_login(accessioner)
    assert not any(action in text(client.get(url("receipt", receipt))) for action in actions)
    assert url("close", outage) not in text(client.get(url("outage", outage)))
    for action in (*actions, url("close", outage), url("reopen", outage)):
        assert client.get(action).status_code == 403
    client.force_login(supervisor)
    page = text(client.get(url("receipt", receipt)))
    assert all(action in page for action in actions)
    assert "Another paper receipt names the same case" in page and "T-2" in page
    assert url("close", outage) in text(client.get(url("outage", outage)))


def test_from_opening_a_list_to_closing_it(client, supervisor, start, entry, case):
    client.force_login(supervisor)
    client.post(
        url("open"),
        {"started_at": local(start), "ended_at": local(start + timedelta(hours=3))},
    )
    outage = Outage.objects.get()
    page = client.post(url("receipt-enter", outage), entry(), follow=True)
    assert "Paper receipt T-001 entered: unmatched." in text(page)
    assert "The list cannot be closed yet" in text(page)
    receipt = PaperReceipt.objects.get()
    assert (receipt.received_at, receipt.entered_by) == (start + timedelta(hours=1), supervisor)
    page = client.post(
        url("receipt-match", receipt),
        {"expected_revision": 1, "case_number": case.number},
        follow=True,
    )
    assert "Example Dermatology Clinic" in text(page) and case.number in text(page)
    assert "The case records a different receipt than the paper log" in text(page)
    drawn = client.post(url("close", outage), {"expected_revision": 1, "paper_total": 4})
    assert "This list has 1 receipt on the paper log and you counted 4" in text(drawn)
    page = client.post(
        url("close", outage), {"expected_revision": 1, "paper_total": 1}, follow=True
    )
    assert "counted 1 receipt on the paper log" in text(page)
    assert "A supervisor can reopen it" in text(client.get(url("receipt-enter", outage)))
    page = client.post(
        url("reopen", outage), {"expected_revision": 2, "reason": "One line missed."}, follow=True
    )
    assert "List reopened" in text(page) and "One line missed." in text(page)


def test_a_repeated_number_links_the_earlier_entry(client, accessioner, outage, enter, entry, case):
    first = enter("T-001", case_number=case.number)
    client.force_login(accessioner)
    page = text(client.post(url("receipt-enter", outage), entry(number="t-001")))
    assert "Already entered" in page and url("receipt", first) in page and case.number in page
    assert 'value="t-001"' in page
    assert PaperReceipt.objects.count() == 1


def test_corrections_show_what_they_replaced(client, supervisor, enter, case, other_case):
    receipt = enter(case_number=case.number)
    client.force_login(supervisor)
    client.post(
        url("receipt-match", receipt),
        {"expected_revision": 2, "case_number": other_case.number, "reason": "Wrong line read."},
    )
    page = text(client.get(url("receipt", receipt)))
    assert case.number in page and other_case.number in page and "Wrong line read." in page
    drawn = client.get(url("receipt-correct", receipt)).context["form"]
    data = {name: drawn[name].value() for name in drawn.fields}
    data |= {"received_at": local(receipt.received_at), "number": "T-009", "reason": "Misread."}
    client.post(url("receipt-correct", receipt), data)
    page = text(client.get(url("receipt", receipt)))
    assert "Paper receipt T-009" in page and "Misread." in page
    # A form drawn before that change saves nothing and says so.
    stale = client.post(url("receipt-correct", receipt), data | {"number": "T-010"})
    assert services.CHANGED in text(stale)


def test_a_supervisor_resolves_what_is_left(client, supervisor, enter, case):
    first, second = (enter(number, case_number=case.number) for number in ("T-1", "T-2"))
    client.force_login(supervisor)
    form = client.get(url("receipt-confirm", first)).context["form"]
    client.post(
        url("receipt-confirm", first),
        {
            "expected_revision": 2,
            "conflicts": form["conflicts"].value(),
            "reason": "Two containers, one case.",
        },
    )
    client.post(
        url("receipt-without-case", second),
        {"expected_revision": 2, "on_log": "no", "reason": "Entered twice."},
    )
    second.refresh_from_db()
    assert second.outcome == Outcome.NOT_ON_LOG
    assert services.NOT_CONFLICTING in text(client.get(url("receipt-confirm", first)))


def test_the_filters_find_what_is_unresolved(client, supervisor, outage, enter, case):
    enter("T-1", case_number=case.number)
    enter("T-2", case_number=case.number)
    enter("T-3")
    client.force_login(supervisor)

    def found(**params):
        rows = client.get(url("outage", outage), params).context["page_obj"]
        return [row["receipt"].number for row in rows]

    assert found(status="unresolved") == ["T-1", "T-2", "T-3"]
    assert found(status="conflicting") == ["T-1", "T-2"]
    assert found(status="unmatched") == found(q="T-3") == ["T-3"]
    assert found(status="matched") == [] and found(q=case.number) == ["T-1", "T-2"]
    listed = client.get(url("list"), {"q": "T-"}).context["page_obj"]
    assert [(row.receipt_count, row.unresolved) for row in listed] == [(3, 3)]


def test_no_page_names_the_patient_and_the_case_read_is_recorded(
    client, supervisor, outage, enter, case
):
    receipt = enter(case_number=case.number)
    client.force_login(supervisor)
    for page in (url("list"), url("outage", outage), url("receipt-match", receipt)):
        shown = text(client.get(page))
        assert not any(name in shown for name in PATIENT)
    before = AccessRecord.objects.filter(object_type="cases.case", kind="record").count()
    shown = text(client.get(url("receipt", receipt)))
    assert not any(name in shown for name in PATIENT)
    notes = AccessRecord.objects.filter(object_type="cases.case", kind="record")
    assert notes.count() == before + 1
    note = notes.latest("pk")
    assert (note.object_id, note.patient_at_read_id) == (
        str(case.pk),
        Case.objects.get(pk=case.pk).patient_id,
    )


def test_the_queries_do_not_grow_with_the_receipts(client, supervisor, outage, enter, case):
    client.force_login(supervisor)

    def queries():
        with CaptureQueriesContext(connection) as captured:
            text(client.get(url("outage", outage)))
        return len(captured)

    enter("T-1", case_number=case.number)
    queries()  # the first visit saves the list's preferences
    few = queries()
    for number in range(2, 40):
        enter(f"T-{number}", case_number=case.number)
    assert queries() == few


def test_a_conflict_after_closing_is_named_with_what_to_do(
    client, supervisor, accessioner, outage, enter, act, case, start
):
    receipt = enter(case_number=case.number)
    act(services.close_outage, supervisor, outage, paper_total=1)
    later = services.open_outage(
        actor=accessioner, started_at=start, ended_at=start + timedelta(hours=3)
    )
    enter("T-9", outage_id=later.pk, case_number=case.number)
    client.force_login(supervisor)
    assert "Reopen the list to resolve it." in text(client.get(url("outage", outage)))
    assert "A supervisor can reopen it." in text(client.get(url("receipt", receipt)))
    shown = text(client.get(url("outage", later)))
    assert f'{url("outage", outage)}">{outage}</a>' in shown and "part of the same time" in shown
    client.force_login(accessioner)
    assert "A supervisor can reopen the list." in text(client.get(url("outage", outage)))


def test_the_confirm_form_carries_only_the_receipts_it_shows(
    client, monkeypatch, supervisor, enter, case
):
    first, second = (enter(number, case_number=case.number) for number in ("T-1", "T-2"))
    read = selectors.receipt_page

    def then_another(*args):
        page = read(*args)
        if not PaperReceipt.objects.filter(number="T-3").exists():
            enter("T-3", case_number=case.number)
        return page

    monkeypatch.setattr(selectors, "receipt_page", then_another)
    client.force_login(supervisor)
    response = client.get(url("receipt-confirm", first))
    shown = text(response)
    assert "T-2" in shown and "T-3" not in shown
    seen = response.context["form"]["conflicts"].value()
    assert seen == f"shared-{second.pk}"
    refused = client.post(
        url("receipt-confirm", first),
        {"expected_revision": 2, "conflicts": seen, "reason": "Two containers, one case."},
    )
    assert services.CHANGED in text(refused)
    first.refresh_from_db()
    assert not first.shared_confirmed
