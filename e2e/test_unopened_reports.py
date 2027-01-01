"""The demo's pathologist signs a report. Client services finds it in Reports not opened, the
practice opens it in the portal, and it leaves the list while Report delivery shows when it was
first opened. At phone and desktop widths, on the demonstration's synthetic data."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total
from test_diagnosis import open_review, switch_to
from test_keyboard_focus import assert_focus_ring
from test_requisition_queues import check_help, check_layout
from test_sign_out import header, sign_button

from cases.seed import demo_cases
from reports.models import ReportVersion
from reports.unopened_queue import TITLE

pytestmark = pytest.mark.django_db(transaction=True)
REFERENCE = "DEMO-REQ-003"  # ordered by the practice of demo_client


def open_list(page, view):
    """From the sidebar, as staff do when nothing is late."""
    page.goto(reverse("dashboard"))
    if view.phone:
        page.get_by_role("button", name="Menu", exact=True).click()
    page.locator("#vr-nav").get_by_role("link", name=TITLE, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(TITLE)


def opened_fact(page):
    return page.locator(".vr-facts > div").filter(has_text="Opened by the ordering organization")


def test_a_signed_report_waits_until_the_practice_opens_it(page: Page, demo, view: View):
    case = demo_cases([REFERENCE])[REFERENCE]
    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    number = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1)).to_have_text(number)
    version = ReportVersion.objects.get(number=number)

    switch_to(page, "demo_client_services", demo.password)
    page.goto(reverse("dashboard"))
    figure = page.locator('[data-figure="reports_not_opened_past_limit"]')
    assert figure_count(figure) == 0  # signed today: it waits, and is not late
    expect(figure).to_contain_text("Limit 3 days (demonstration value)")
    figure.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(TITLE)
    assert list_total(page) == 0
    open_list(page, view)
    assert list_total(page) == 1
    row = page.locator("tbody tr")
    for text in (number, "(demonstration)", case.client.name, "0 days", "An account can open it"):
        expect(row).to_contain_text(text)
    expect(row).not_to_contain_text("Past limit")
    main = page.get_by_role("main")
    for private in (case.patient.family_name, case.patient.number, REFERENCE):
        expect(main).not_to_contain_text(private)
    check_layout(page, view, TITLE)
    check_help(page, "reports-unopened")
    link = row.get_by_role("link", name=number, exact=True)
    assert_focus_ring(link)
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Report delivery")
    expect(opened_fact(page)).to_contain_text("Not opened in the portal")
    check_layout(page, view, "Report delivery")

    switch_to(page, "demo_client", demo.password)
    page.goto(reverse("portal:case", args=[case.pk]))
    expect(page.get_by_role("table", name="Signed reports", exact=True)).to_contain_text(number)

    switch_to(page, "demo_client_services", demo.password)
    open_list(page, view)
    assert list_total(page) == 0
    expect(page.get_by_text("No unopened report versions", exact=True)).to_be_visible()
    check_layout(page, view, TITLE)
    page.goto(reverse("reports:delivery", args=[version.number]))
    expect(opened_fact(page)).to_contain_text(
        re.compile(r"First opened in the portal \d{4}-\d{2}-\d{2} \d{2}:\d{2}")
    )
    expect(page.get_by_role("main")).not_to_contain_text("demo_client")
    check_layout(page, view, "Report delivery")
    assert page.console_errors == []
