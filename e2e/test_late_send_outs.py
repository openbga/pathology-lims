"""An administrator sets the limit, client services opens the late send-out from the dashboard and
receives its original, and a supervisor stops the wait after that original is withdrawn. At phone
and desktop widths, on the demonstration's synthetic data."""

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total
from test_diagnosis import switch_to
from test_keyboard_focus import assert_focus_ring
from test_marker_setup import check_help, check_layout, open_form
from test_referral_originals import RECEIVE, WITHDRAW, upload

from cases.days import laboratory_date
from cases.seed import DEMO_LATE_SEND_OUT, demo_cases
from referrals.seed import DEMO_LABORATORY_CODE
from referrals.waiting_list import TITLE

pytestmark = pytest.mark.django_db(transaction=True)
LIMIT = "Days before a send-out report counts as late"


def late_figure(page):
    page.goto(reverse("dashboard"))
    return page.locator('[data-figure="send_out_reports_past_limit"]')


def report_state(page):
    return page.get_by_role("region", name="Report receipt", exact=True)


def test_a_late_send_out_is_followed_up_until_its_report_arrives(page: Page, demo, view: View):
    case = demo_cases([DEMO_LATE_SEND_OUT])[DEMO_LATE_SEND_OUT]
    number = f"{case.number}-SEND-1"
    waited = f"{(laboratory_date(timezone.now()) - laboratory_date(case.received_at)).days} days"
    password = "Limit-admin-" + demo.password
    make_user("e2e_limit_admin", password, "admin")
    sign_in(page, "e2e_limit_admin", password)
    page.goto(reverse("lab-profile"))
    dialog = open_form(page, "Edit send-out report limit")
    check_help(page, dialog, "core-lab-send-out-report-limit-form", "Mark late send-outs")
    field(dialog, LIMIT).fill("10")
    field(dialog, "Reason").fill("Synthetic policy.")
    dialog.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-facts > div").filter(has_text=LIMIT)).to_contain_text("10 days")

    switch_to(page, "demo_client_services", demo.password)
    figure = late_figure(page)
    assert figure_count(figure) == 1
    expect(figure).to_contain_text("Limit 10 days")
    figure.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(TITLE)
    assert list_total(page) == 1
    row = page.locator("tbody tr")
    for text in (number, "(demonstration)", "Waiting", waited, "Past limit", "1 still out"):
        expect(row).to_contain_text(text)
    main = page.get_by_role("main")
    for private in (case.patient.family_name, case.patient.number):
        expect(main).not_to_contain_text(private)
    check_layout(page, view, TITLE)
    check_help(page, page, "referrals-send-outs", "Follow up on a late report")
    link = row.get_by_role("link", name=number, exact=True)
    assert_focus_ring(link)
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(number)
    for text in ("Waiting", waited, "Past limit"):
        expect(report_state(page)).to_contain_text(text)
    expect(page.get_by_role("link", name="Stop waiting")).to_have_count(0)
    check_layout(page, view, "late send-out")

    page.get_by_role("link", name="Original reports", exact=True).press("Enter")
    dialog = open_form(page, RECEIVE)
    field(dialog, "Report number").fill("00003-EXAMPLE")
    field(dialog, "Performing laboratory codes").fill(DEMO_LABORATORY_CODE)
    upload(dialog)
    dialog.get_by_role("button", name=RECEIVE, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("region", name="Original 1", exact=True)).to_be_visible()
    assert figure_count(late_figure(page)) == 0

    # The original is withdrawn for good: the send-out is late again until someone stops the wait.
    switch_to(page, "demo_supervisor", demo.password)
    page.goto(f"{reverse('referrals:dispatch-list')}?q={number}")
    row = page.locator("tbody tr")
    expect(row).to_contain_text("Received")
    row.get_by_role("link", name=number, exact=True).press("Enter")
    record = page.url
    page.get_by_role("link", name="Original reports", exact=True).press("Enter")
    dialog = open_form(page, WITHDRAW)
    field(dialog, "Reason").fill("Synthetic withdrawal.")
    dialog.get_by_role("button", name=WITHDRAW, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    page.goto(record)
    for text in ("Waiting", "Original withdrawn", waited, "Past limit"):
        expect(report_state(page)).to_contain_text(text)
    dialog = open_form(page, "Stop waiting")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(dialog.get_by_text("It cannot be undone.", exact=False)).to_be_visible()
    check_layout(page, view, "stop waiting dialog")
    check_help(page, dialog, "referrals-dispatch-stop", "Stop waiting for a replacement")
    field(dialog, "Reason").fill("Synthetic: no replacement will come.")
    dialog.get_by_role("button", name="Stop waiting", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    for text in ("No longer expected", "Stopped waiting after original 1", "no replacement will"):
        expect(report_state(page)).to_contain_text(text)
    expect(page.get_by_role("link", name="Stop waiting")).to_have_count(0)
    check_layout(page, view, "send-out after the wait was stopped")
    switch_to(page, "demo_client_services", demo.password)
    assert figure_count(late_figure(page)) == 0
    assert page.console_errors == []
