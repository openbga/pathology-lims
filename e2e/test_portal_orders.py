"""A practice submits a surgical pathology order in the portal and prints its requisition; the
laboratory's client services finds it by request number, and an account without the right to order
is told whom to ask. At phone and desktop widths, on the demonstration's synthetic data."""

import re

import pytest
from conftest import View
from helpers import field, grid_search, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check

from portal_orders.models import PortalOrder

pytestmark = pytest.mark.django_db(transaction=True)


def open_requisition(page: Page, number: str) -> bytes:
    with page.expect_download() as event:
        page.get_by_role("link", name="Download requisition").click()
    assert event.value.suggested_filename == f"{number}.pdf"
    return event.value.path().read_bytes()


def fill(page: Page, name: str, value: str) -> None:
    field(page, name).fill(value)


def test_a_practice_orders_and_the_laboratory_finds_the_order(page: Page, demo, view: View):
    problems = []
    sign_in(page, "demo_client", demo.password)
    page.goto("/portal/orders/")
    check(page, "orders", problems)
    page.get_by_role("link", name="New order").click()
    expect(page.get_by_role("heading", level=1, name="New order")).to_be_visible()
    expect(page.get_by_text("Ordering clinician: Avery Example-Hale, MD")).to_be_visible()
    open_help(page)
    assert help_id(page) == "portal-order-form"
    page.keyboard.press("Escape")
    fill(page, "Family name", "Zzjourney")
    fill(page, "Given names", "Quill")
    fill(page, "Your patient number", "ZZ-5150")
    fill(page, "Examination requested", "Histologic examination")
    pick(field(page, "Site"), label="Main office")
    fill(page, "Collection date", "2026-03-02")
    fill(page, "Clinical history", "Synthetic history for the journey.")
    fill(page, "Source", "Skin of back, shave biopsy")
    page.get_by_role("button", name="Add specimen").click()
    second = page.get_by_role("group", name="Specimen 2")
    expect(second.get_by_label(re.compile("^Source"))).to_be_focused()
    expect(field(page, "Family name")).to_have_value("Zzjourney")
    second.get_by_label(re.compile("^Source")).fill("Skin of left arm, punch biopsy")
    pick(second.get_by_label(re.compile("^Laterality")).first, label="Left")
    check(page, "new order", problems)
    page.get_by_role("button", name="Submit order").click()
    expect(page.get_by_text(re.compile(r"Order RQ-\d+ submitted\."))).to_be_visible()
    order = PortalOrder.objects.get(family_name="Zzjourney")
    expect(page.get_by_role("heading", level=1, name=order.number)).to_be_visible()
    assert [row["laterality"] for row in order.specimens] == ["", "left"]
    check(page, "order", problems)
    assert open_requisition(page, order.number).startswith(b"%PDF-")

    page.context.clear_cookies()
    sign_in(page, "demo_client_site", demo.password)
    page.goto("/portal/orders/")
    expect(page.get_by_text("Ordering is not set up")).to_be_visible()
    expect(page.get_by_role("link", name="New order")).to_have_count(0)
    check(page, "orders without the right", problems)

    page.context.clear_cookies()
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/portal-orders/")
    if view.phone:
        from test_phone_layout import open_filter_sheet

        open_filter_sheet(page).get_by_role("searchbox").fill(order.number)
        page.keyboard.press("Enter")
    else:
        search = grid_search(page, "Filter portal orders")
        search.fill(order.number)
        search.press("Enter")
    page.get_by_role("link", name=order.number, exact=True).click()
    expect(page.get_by_text("Skin of left arm, punch biopsy")).to_be_visible()
    main = page.get_by_role("main")
    for private in ("Zzjourney", "Quill", "ZZ-5150"):
        expect(main).not_to_contain_text(private)
    check(page, "staff order", problems)
    assert open_requisition(page, order.number).startswith(b"%PDF-")
    # Finger targets are a phone's; every width must fit without scrolling sideways.
    found = [item for item in problems if view.phone or "sideways" in item]
    assert not found, "\n".join(found)
