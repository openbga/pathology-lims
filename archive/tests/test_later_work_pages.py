"""What the pages for later work say about a signed case's lent and disposed-of material. They never
name the borrower, the requester or the purpose of a loan."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from further_work import selectors as work
from further_work import services as orders
from further_work.tests.test_panels import panel as panel
from referrals.tests.test_dispatch import outside as outside
from reports.tests.addenda import synthetic_pdf as synthetic_pdf

from .later_work import BORROWER, bring_back, dispose, lend, new_loan
from .test_later_work import act, order

pytestmark = pytest.mark.django_db

PRIVATE = (BORROWER, "Example Oncology Group", "Second opinion")


@pytest.fixture
def received():
    return timezone.now() - datetime.timedelta(days=10)


def read(client, user, name, *args):
    client.force_login(user)
    response = client.get(reverse(name, args=args))
    assert response.status_code == 200
    text = " ".join(response.content.decode().split())
    assert not any(words in text for words in PRIVATE)
    return text


def reasons(page):
    """{identifier: reason} of the send-out form's unavailable blocks and slides."""
    return dict(
        re.findall(r'<th scope="row"[^>]*>([^<]+)</th><td>[^<]*</td><td>([^<]*)</td>', page)
    )


def test_the_order_and_send_out_pages_leave_out_a_lent_block(
    client, signed, signer, histotechnologist, outside
):
    case = signed.case.pk
    loan = lend(histotechnologist, signed.case, signed.block_id)

    page = read(client, signer, "further_work:order", case)
    assert "No available source" in page and 'name="source"' not in page
    page = read(client, histotechnologist, "referrals:dispatch-create", case)
    assert reasons(page)[signed.block_id] == "On loan"

    bring_back(histotechnologist, loan, signed.block_id)
    page = read(client, signer, "further_work:order", case)
    assert f"block:{signed.block.pk}" in page and "out on a send-out or on loan" in page
    page = read(client, histotechnologist, "referrals:dispatch-create", case)
    assert signed.block_id not in reasons(page)


def test_the_panel_page_says_there_is_no_source_when_all_are_lent(
    client, signed, signer, panel, histotechnologist
):
    (offered,) = work.options(signer, signed.case.pk).panels
    place = signed.case.pk, offered.pk
    loan = lend(histotechnologist, signed.case, signed.block_id)
    page = read(client, signer, "further_work:order-panel", *place)
    assert "This case has no available block or slide to order from." in page
    assert "This panel revision is no longer available" not in page
    bring_back(histotechnologist, loan, signed.block_id)
    page = read(client, signer, "further_work:order-panel", *place)
    assert f"block:{signed.block.pk}" in page


def test_the_send_out_page_says_a_block_was_disposed_of(
    client, signed, due_rules, authorizer, histotechnologist, outside
):
    dispose(authorizer, histotechnologist, signed.case)
    page = read(client, histotechnologist, "referrals:dispatch-create", signed.case.pk)
    assert reasons(page)[signed.block_id] == "Disposed of"


def test_a_completed_order_says_why_it_cannot_be_reopened(
    client, signed, signer, histotechnologist
):
    request = orders.place(**order(signer, signed))
    act(histotechnologist, request, "produce")
    place = signed.case.pk, request.pk
    assert "Withdraw completion" in read(client, signer, "further_work:detail", *place)

    loan = lend(histotechnologist, signed.case, signed.block_id)
    page = read(client, signer, "further_work:detail", *place)
    assert "The source material is on loan. Record its return before reopening this order." in page
    assert reverse("further_work:invalidate", args=place) not in page
    # The completion is still reported in an addendum.
    assert "Add addendum" in page
    bring_back(histotechnologist, loan, signed.block_id)
    page = read(client, signer, "further_work:detail", *place)
    assert reverse("further_work:invalidate", args=place) in page


def test_the_loan_page_names_the_order_that_needs_the_block(
    client, signed, signer, histotechnologist
):
    request = orders.place(**order(signer, signed))
    loan = new_loan(histotechnologist, signed.case)
    client.force_login(histotechnologist)
    page = client.post(
        reverse("archive:loan", args=[loan.pk]), {"identifier": signed.block_id}, follow=True
    ).content.decode()
    assert f"{signed.block_id} is needed for {signed.case.number}-FWORK-{request.sequence}." in page
    assert not loan.items.exists()
