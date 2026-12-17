"""Sign the demo's manual copies and clear the delivery queue one destination at a time."""

import re
from math import floor

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total
from test_diagnosis import open_review, switch_to
from test_keyboard_focus import assert_focus_ring
from test_requisition_queues import check_help, check_layout
from test_sign_out import header, sign_button

from cases.seed import demo_cases
from reports.delivery_queue import TITLE
from reports.models import ManualDelivery, ReportVersion
from reports.seed import EXAMPLE

pytestmark = pytest.mark.django_db(transaction=True)


def open_queue(page, view, count):
    page.goto(reverse("dashboard"))
    figure = page.locator('[data-figure="report_versions_not_delivered"]')
    expect(figure).to_be_visible()
    assert figure_count(figure) == count
    if count:
        expect(figure).to_contain_text("Oldest signed")
        expect(figure).to_contain_text("1 demonstration record")
    assert_focus_ring(figure)
    figure.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(TITLE)
    assert list_total(page) == count
    check_layout(page, view, TITLE)


def open_delivery(page, version):
    link = page.get_by_role("rowheader").get_by_role("link", name=version.number, exact=True)
    assert_focus_ring(link)
    link.press("Enter")
    expect(page).to_have_url(
        re.compile(re.escape(reverse("reports:delivery", args=[version.number])))
    )
    expect(page.get_by_role("heading", level=1)).to_have_text("Report delivery")


def destination(page, method):
    return (
        page.get_by_role("region", name="Destinations", exact=True)
        .locator("tbody tr")
        .filter(has=page.locator("td").filter(has_text=re.compile(rf"^{method}$")))
    )


def record(page, view, version, method, endpoint):
    row = destination(page, method)
    expect(row).to_contain_text("Awaiting delivery")
    action = row.get_by_role("link", name="Record delivery", exact=True)
    assert_focus_ring(action)
    action.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    check_layout(page, view, "Record delivery")
    # The form records whole seconds. Wait only if the report was signed this second.
    page.wait_for_function(
        "second => Date.now() >= second * 1000", arg=floor(version.signed_at.timestamp()) + 1
    )
    sent = field(dialog, "Sent at")
    sent.fill(timezone.localtime().strftime("%Y-%m-%d %H:%M:%S"))
    sent.press("Tab")
    field(dialog, "Destination used").fill(endpoint)
    dialog.get_by_label(
        "I checked the destination used for this recipient and delivery method."
    ).check()
    dialog.get_by_role("button", name="Record delivery", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(row).to_contain_text("Delivered")


def test_demo_print_and_fax_keep_one_version_waiting_until_both_are_recorded(
    page: Page, demo, view: View
):
    case = demo_cases([EXAMPLE])[EXAMPLE]
    assert not ReportVersion.objects.exists()
    assert not ManualDelivery.objects.exists()

    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).press("Enter")
    number = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1)).to_have_text(number)
    version = ReportVersion.objects.get(number=number)
    assert not ManualDelivery.objects.exists()
    switch_to(page, "demo_client_services", demo.password)
    open_queue(page, view, 1)
    check_help(page, "reports-undelivered")
    expect(page.get_by_role("rowheader")).to_contain_text("(demonstration)")
    open_delivery(page, version)
    check_layout(page, view, "Report delivery")
    record(page, view, version, "Print", "Hand delivered to the synthetic north-site office")
    open_queue(page, view, 1)
    open_delivery(page, version)
    expect(destination(page, "Print")).to_contain_text("Delivered")
    record(page, view, version, "Fax", "555-0151")
    open_queue(page, view, 0)
    expect(page.get_by_text("No report versions awaiting delivery", exact=True)).to_be_visible()
    assert ManualDelivery.objects.filter(destination__version=version).count() == 2
    assert page.console_errors == []
