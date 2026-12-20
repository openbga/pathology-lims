"""The Loans and retrievals pages, their forms, the case page's loans and the dashboard figures."""

import datetime
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from archive import loans
from archive.models import Loan, LoanItem
from cases.days import day_start, laboratory_date
from core.models import AccessKind, AccessRecord

from .test_loans import AUTHORIZATION, BORROWER, PURPOSE, REQUESTER, authorize, request, today

pytestmark = pytest.mark.django_db

LOANS = reverse("archive:loans")
NEW = reverse("archive:loan-create")


def loan_url(loan, name="archive:loan"):
    return reverse(name, args=[loan.pk])


def noted(user, case):
    return AccessRecord.objects.filter(
        account=user, kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).exists()


def listed(client, url=LOANS, **query):
    response = client.get(url, query)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    return response


def dashboard(client, user):
    client.force_login(user)
    response = client.get(reverse("dashboard"), {"role": "histotechnologist"})
    assert response.status_code == 200 and not response.context["failed"]
    return {item["key"]: item for item in response.context["figures"]}


def test_every_staff_role_reads_loans_and_only_filers_change_them(
    client, signed, histotechnologist, pathologist, portal_user
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    assert client.get(LOANS).status_code == 302
    client.force_login(portal_user)
    assert client.get(LOANS).status_code == 403
    assert client.get(loan_url(loan)).status_code == 403
    client.force_login(pathologist)
    response = listed(client)
    assert f'href="{loan_url(loan)}"'.encode() in response.content
    assert f'href="{NEW}"'.encode() not in response.content
    page = client.get(loan_url(loan))
    assert page.status_code == 200 and page.context["form"] is None
    assert BORROWER.encode() in page.content and PURPOSE.encode() in page.content
    assert noted(pathologist, signed.case)
    for name in ("archive:loan-authorize", "archive:loan-cancel", "archive:loan-return"):
        assert f'href="{loan_url(loan, name)}"'.encode() not in page.content
        assert client.get(loan_url(loan, name)).status_code == 403
    assert client.get(NEW).status_code == 403
    assert client.post(loan_url(loan), {"identifier": signed.block_id}).status_code == 403
    assert not LoanItem.objects.exists()
    assert client.get(reverse("archive:loan", args=[98765])).status_code == 404


def test_a_filer_records_a_request_and_a_loan_and_scans_items_out_and_back(
    client, signed, histotechnologist
):
    client.force_login(histotechnologist)
    assert client.get(NEW).status_code == 200
    response = client.post(
        NEW,
        {
            "case_number": signed.case.number.lower(),
            "requester": REQUESTER,
            "needed_by": (today() + datetime.timedelta(days=5)).isoformat(),
            "purpose": PURPOSE,
        },
    )
    loan = Loan.objects.get()
    assert response.status_code == 302 and response["Location"] == loan_url(loan)
    page = client.get(loan_url(loan))
    assert page.context["form"] is None and page.context["page"].status == "requested"
    assert f'href="{loan_url(loan, "archive:loan-authorize")}"'.encode() in page.content

    url = loan_url(loan, "archive:loan-authorize")
    form = client.get(url).context["form"]
    assert form.initial == {"expected_revision": 1}
    response = client.post(
        url,
        {
            "expected_revision": "1",
            "borrower": BORROWER,
            "authorization": AUTHORIZATION,
            "due_on": (today() + datetime.timedelta(days=30)).isoformat(),
        },
    )
    assert response.status_code == 302 and response["Location"] == loan_url(loan)
    page = client.get(loan_url(loan))
    assert page["Permissions-Policy"].count("camera=(self)") == 1
    assert b"Nothing sent yet" in page.content

    response = client.post(loan_url(loan), {"identifier": signed.block_id}, follow=True)
    assert f"{signed.block_id} sent out on loan {loan.pk}.".encode() in response.content
    client.post(loan_url(loan), {"identifier": signed.slide_id})
    page = client.get(loan_url(loan))
    assert [row.item.identifier for row in page.context["page"].out] == [
        signed.block_id,
        signed.slide_id,
    ]
    assert f'href="{loan_url(loan, "archive:loan-return")}"'.encode() in page.content

    url = loan_url(loan, "archive:loan-return")
    response = client.post(url, {"identifier": signed.block_id, "condition": "damaged"})
    assert response.status_code == 200
    assert response.context["form"].errors == {"note": [loans.NOTE_NEEDED]}
    assert response.context["form"]["identifier"].value() == signed.block_id
    response = client.post(
        url, {"identifier": signed.block_id, "condition": "damaged", "note": "Cracked wax"}
    )
    assert response.status_code == 302 and response["Location"] == url
    response = client.post(url, {"identifier": signed.slide_id, "condition": "as_sent"})
    assert response.status_code == 302 and response["Location"] == loan_url(loan)
    page = client.get(loan_url(loan))
    assert page.context["page"].status == "returned"
    assert b"Damaged: Cracked wax" in page.content
    assert [entry["title"] for entry in page.context["page"].history] == [
        "Retrieval requested",
        "Loan recorded",
        "Sent out",
        "Sent out",
        "Returned",
        "Returned",
    ]
    again = client.get(url)
    assert again.context["blocked"] == "Nothing is out on this loan."
    assert again.context["form"] is None


def test_a_refused_scan_names_the_problem_with_an_empty_field(
    client, case, material, signed, histotechnologist
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    client.force_login(histotechnologist)
    response = client.post(loan_url(loan), {"identifier": f"{case.number}-A1"})
    assert response.status_code == 200
    assert response.context["problem"] == (
        f"{case.number}-A1 is not of case {signed.case.number}, the case this loan is for."
    )
    assert response.context["form"]["identifier"].value() in (None, "")
    assert response.context["form"].fields["identifier"].widget.attrs["aria-invalid"] == "true"
    two = client.post(loan_url(loan), {"identifier": [signed.block_id, signed.block_id]})
    assert two.context["problem"] == loans.UNKNOWN
    assert not LoanItem.objects.exists()


def test_a_stale_loan_form_keeps_the_typing_and_cancelling_says_why_it_is_unavailable(
    client, signed, histotechnologist, supervisor
):
    loan = request(histotechnologist, signed.case)
    client.force_login(supervisor)
    loans.cancel_loan(
        actor=histotechnologist, loan_id=loan.pk, expected_revision=1, reason="Withdrawn"
    )
    response = client.post(
        loan_url(loan, "archive:loan-authorize"),
        {
            "expected_revision": "1",
            "borrower": "Typed borrower",
            "authorization": AUTHORIZATION,
            "due_on": (today() + datetime.timedelta(days=3)).isoformat(),
        },
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert loans.LOAN_CHANGED in form.non_field_errors()
    assert form["borrower"].value() == "Typed borrower"
    blocked = client.get(loan_url(loan, "archive:loan-cancel"))
    assert blocked.context["blocked"] == loans.IS_CANCELLED and blocked.context["form"] is None
    page = client.get(loan_url(loan))
    assert b"Withdrawn" in page.content and page.context["page"].status == "cancelled"

    other = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=other.pk, identifier=signed.block_id)
    blocked = client.get(loan_url(other, "archive:loan-cancel"))
    assert blocked.context["blocked"] == loans.ITEMS_SENT
    response = client.post(
        loan_url(other, "archive:loan-cancel"), {"expected_revision": "2", "reason": "No"}
    )
    assert (
        response.status_code == 200
        and loans.ITEMS_SENT in response.context["form"].errors["__all__"]
    )


def test_the_list_filters_by_status_and_case_and_shows_no_people(
    client, case, material, signed, histotechnologist
):
    requested = request(histotechnologist, case)
    lent = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=lent.pk, identifier=signed.block_id)
    client.force_login(histotechnologist)
    response = listed(client)
    assert response.context["page_obj"].paginator.count == 2
    for private in (REQUESTER, BORROWER, PURPOSE, AUTHORIZATION):
        assert private.encode() not in response.content
    counts = {
        status: listed(client, status=status).context["page_obj"].paginator.count
        for status in ("requested", "authorized", "on_loan", "overdue", "returned", "cancelled")
    }
    assert counts == {
        "requested": 1,
        "authorized": 0,
        "on_loan": 1,
        "overdue": 0,
        "returned": 0,
        "cancelled": 0,
    }
    [row] = listed(client, q=case.number).context["page_obj"]
    assert row["loan"] == requested and row["status"] == "Requested"
    assert listed(client, status="lost").context["page_obj"].paginator.count == 0


def test_the_case_page_lists_its_loans_even_before_sign_out(
    client, case, material, histotechnologist
):
    loan = request(histotechnologist, case)
    client.force_login(histotechnologist)
    response = client.get(reverse("cases:detail", args=[case.pk]))
    [panel] = [
        extra["panel"]
        for extra in response.context["case_panels"]
        if extra["template"] == "archive/_case_panel.html"
    ]
    assert panel.rows == () and panel.loans == ((loan, "Requested"),)
    assert f'href="{loan_url(loan)}"'.encode() in response.content


def test_the_histotechnologist_figures_count_the_lists_they_open(
    client, case, material, signed, histotechnologist, pathologist
):
    figures = dashboard(client, histotechnologist)
    assert figures["retrieval_requests"]["count"] == figures["overdue_loans"]["count"] == 0
    first = request(histotechnologist, case)
    request(histotechnologist, signed.case)
    past = timezone.now() - datetime.timedelta(days=20)
    due = today() - datetime.timedelta(days=3)
    with patch("django.utils.timezone.now", return_value=past):
        late = request(histotechnologist, signed.case, needed_by=laboratory_date(past))
        late = authorize(histotechnologist, late, due_on=due)
    loans.send_item(actor=histotechnologist, loan_id=late.pk, identifier=signed.block_id)

    figures = dashboard(client, histotechnologist)
    requests, overdue = figures["retrieval_requests"], figures["overdue_loans"]
    assert (requests["count"], requests["oldest_at"]) == (2, first.requested_at)
    assert (overdue["count"], overdue["oldest_at"]) == (1, day_start(due))
    assert overdue["waited"] == "3 days"
    for item in (requests, overdue):
        assert listed(client, item["url"]).context["page_obj"].paginator.count == item["count"]
        ahead = listed(client, item["ahead_url"]).context["page_obj"].paginator.count
        assert ahead == item["ahead"] == 0
    client.force_login(pathologist)
    response = client.get(reverse("dashboard"))
    keys = {item["key"] for item in response.context["figures"]}
    assert not keys & {"retrieval_requests", "overdue_loans"}


def test_the_pages_and_the_figures_keep_their_query_budget(
    client, case, material, signed, histotechnologist
):
    client.force_login(histotechnologist)
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    with CaptureQueriesContext(connection) as small_list:
        listed(client)
    with CaptureQueriesContext(connection) as small_page:
        client.get(loan_url(loan))
    dashboard(client, histotechnologist)  # saves the page chosen, once
    with CaptureQueriesContext(connection) as small_dashboard:
        dashboard(client, histotechnologist)
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.slide_id)
    for _ in range(30):
        request(histotechnologist, case)
    with CaptureQueriesContext(connection) as large_list:
        response = listed(client)
    assert response.context["page_obj"].paginator.count == 31
    with CaptureQueriesContext(connection) as large_page:
        client.get(loan_url(loan))
    with CaptureQueriesContext(connection) as large_dashboard:
        dashboard(client, histotechnologist)
    assert len(large_list) <= len(small_list)
    assert len(large_page) <= len(small_page) + 1  # the slides' query, once there is a slide
    assert len(large_dashboard) == len(small_dashboard)


def test_a_refused_return_scan_empties_the_field_and_an_unsigned_case_sends_nothing(
    client, case, material, signed, histotechnologist
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    client.force_login(histotechnologist)
    response = client.post(
        loan_url(loan, "archive:loan-return"),
        {"identifier": signed.slide_id, "condition": "as_sent"},
    )
    form = response.context["form"]
    assert form.errors["identifier"] == [f"{signed.slide_id} is not out on this loan."]
    assert form["identifier"].value() == "" and form["condition"].value() == "as_sent"

    waiting = authorize(histotechnologist, request(histotechnologist, case))
    page = client.get(loan_url(waiting))
    assert page.context["form"] is None and not page.context["page"].signed_out
    assert f"Case {case.number} is not signed out.".encode() in page.content


def test_a_lent_item_offers_no_removal_and_a_cancelled_case_says_so(
    client, case, material, signed, box, histotechnologist, supervisor
):
    from archive import services
    from cases.tests.issued import cancel_case

    filing = services.file_item(
        actor=histotechnologist, box_id=box.pk, identifier=signed.block_id
    ).filing
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    client.force_login(histotechnologist)
    remove = reverse("archive:remove", args=[box.pk, filing.pk])
    page = client.get(reverse("archive:box", args=[box.pk]))
    assert f'href="{remove}"'.encode() not in page.content
    assert b"Back when returned" in page.content
    blocked = client.get(remove)
    assert blocked.context["blocked"] == services.LENT and blocked.context["form"] is None

    waiting = authorize(histotechnologist, request(histotechnologist, case))
    pending = request(histotechnologist, case)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Received in error")
    page = client.get(loan_url(pending))
    assert f"Case {case.number} is cancelled".encode() in page.content
    assert f'href="{loan_url(pending, "archive:loan-authorize")}"'.encode() not in page.content
    blocked = client.get(loan_url(pending, "archive:loan-authorize"))
    assert blocked.context["blocked"] == (
        f"Case {case.number} is cancelled: no material is requested from it."
    )
    page = client.get(loan_url(waiting))
    assert page.context["page"].case_cancelled and page.context["form"] is None
    assert f"Case {case.number} is cancelled".encode() in page.content
    assert f"Case {case.number} is not signed out".encode() not in page.content
    assert "autofocus" not in str(
        client.get(loan_url(loan, "archive:loan-return")).context["form"]["identifier"]
    )
