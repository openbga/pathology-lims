"""A practice submits a surgical pathology order in the portal and prints its requisition; the
laboratory's client services finds it by request number and accessions its case, whose number the
practice then sees. An account without the right to order is told whom to ask. A practice sends a
corrected order, and the laboratory closes the first as replaced by it. At phone and desktop
widths, on the demonstration's synthetic data."""

import re

import pytest
from conftest import View
from helpers import field, grid_search, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_outages import dialog_of
from test_phone_layout import check

from portal_orders.models import OrderAccession, PortalOrder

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

    page.get_by_role("link", name="Accession case", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Accession a case")).to_be_visible()
    open_help(page)
    assert help_id(page) == "portal-orders-accession"
    page.keyboard.press("Escape")
    expect(page.get_by_text("Skin of left arm, punch biopsy")).to_be_visible()
    expect(field(page, "Patient number or identifier")).to_have_value("ZZ-5150")
    check(page, "accession from the order", problems)
    page.get_by_role("button", name="Find patient", exact=True).click()
    page.get_by_role("radio", name="Record a new patient").check()
    expect(field(page, "Family name")).to_have_value("Zzjourney")
    pick(field(page, "Case type"), label="Surgical pathology")
    pick(field(page, "Arrived by"), label="Courier")
    for letter in "AB":
        part = page.get_by_role("group", name=f"Part {letter}", exact=True)
        pick(field(part, "Procedure"), label="Punch biopsy")
        pick(field(part, "Fixative"), label="10% neutral buffered formalin")
    page.get_by_label(re.compile("^I compared the patient")).check()
    check(page, "accession with a new patient", problems)
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_role("link", name="Download portal requisition")).to_be_visible()
    case = OrderAccession.objects.get(order=order).case
    expect(page.get_by_role("heading", level=1)).to_contain_text(case.number)
    assert case.patient.family_name == "Zzjourney" and case.parts.count() == 2
    check(page, "case from the order", problems)
    page.get_by_role("link", name=order.number, exact=True).click()
    expect(page.get_by_role("link", name=case.number)).to_be_visible()
    expect(page.get_by_role("link", name="Accession case", exact=True)).to_have_count(0)

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto(f"/portal/orders/{order.number}/")
    expect(page.get_by_role("main")).to_contain_text(case.number)
    check(page, "order with its case", problems)
    # Finger targets are a phone's; every width must fit without scrolling sideways.
    found = [item for item in problems if view.phone or "sideways" in item]
    assert not found, "\n".join(found)


def submit_order(page: Page, source: str, side: str) -> PortalOrder:
    page.goto("/portal/orders/new/")
    fill(page, "Family name", "Zzreplaced")
    fill(page, "Your patient number", "ZZ-6160")
    fill(page, "Examination requested", f"Examination of the {side.lower()} arm")
    pick(field(page, "Site"), label="Main office")
    fill(page, "Collection date", "2026-03-02")
    fill(page, "Source", source)
    pick(field(page, "Laterality"), label=side)
    page.get_by_role("button", name="Submit order").click()
    expect(page.get_by_text(re.compile(r"Order RQ-\d+ submitted\."))).to_be_visible()
    return PortalOrder.objects.latest("pk")


def test_a_corrected_order_replaces_the_first(page: Page, demo, view: View):
    problems = []
    sign_in(page, "demo_client", demo.password)
    wrong = submit_order(page, "Skin of right arm, shave biopsy", "Right")
    corrected = submit_order(page, "Skin of left arm, shave biopsy", "Left")

    page.context.clear_cookies()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/portal-orders/{wrong.number}/")
    page.get_by_role("link", name="Close order", exact=True).click()
    dialog = dialog_of(page, "Close order")
    check(page, "close order", problems)
    dialog.get_by_role("radio", name="Replaced by another order").check()
    fill(dialog, "Request number of the replacement", corrected.number)
    fill(dialog, "Reason", "Synthetic: the practice sent a corrected order.")
    # Saved at once, the form first shows the order the number names.
    dialog.get_by_role("button", name="Close order", exact=True).click()
    shown = dialog.get_by_role("region", name="Replacement")
    expect(shown).to_contain_text("Examination of the left arm")
    expect(shown).to_contain_text("Avery Example-Hale, MD")
    expect(field(dialog, "Reason")).to_have_value("Synthetic: the practice sent a corrected order.")
    expect(dialog).not_to_contain_text("Zzreplaced")
    check(page, "close order with its replacement", problems)
    dialog.get_by_role("button", name="Close order", exact=True).click()
    expect(page.get_by_text(f"{wrong.number} closed.")).to_be_visible()
    expect(page.get_by_role("link", name="Accession case", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name=corrected.number, exact=True)).to_be_visible()
    check(page, "closed order", problems)
    page.goto("/portal-orders/?case=closed")
    expect(page.get_by_role("link", name=wrong.number, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=corrected.number, exact=True)).to_have_count(0)
    check(page, "closed orders", problems)

    page.goto(f"/portal-orders/{wrong.number}/")
    page.get_by_role("link", name="Reopen order", exact=True).click()
    dialog = dialog_of(page, "Reopen order")
    expect(dialog).to_contain_text("Synthetic: the practice sent a corrected order.")
    check(page, "reopen order", problems)
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto("/portal/orders/")
    expect(page.get_by_role("main").get_by_text(re.compile("^Replaced")).first).to_be_visible()
    check(page, "orders with a replaced one", problems)
    page.goto(f"/portal/orders/{wrong.number}/")
    expect(page.get_by_role("link", name="Download requisition")).to_have_count(0)
    check(page, "replaced order", problems)
    page.get_by_role("link", name=corrected.number, exact=True).click()
    expect(page.get_by_role("link", name="Download requisition")).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/portal-orders/{corrected.number}/")
    page.get_by_role("link", name="Accession case", exact=True).click()
    page.get_by_role("button", name="Find patient", exact=True).click()
    page.get_by_role("radio", name="Record a new patient").check()
    pick(field(page, "Case type"), label="Surgical pathology")
    pick(field(page, "Arrived by"), label="Courier")
    part = page.get_by_role("group", name="Part A", exact=True)
    pick(field(part, "Procedure"), label="Punch biopsy")
    pick(field(part, "Fixative"), label="10% neutral buffered formalin")
    page.get_by_label(re.compile("^I compared the patient")).check()
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_role("link", name="Download portal requisition")).to_be_visible()
    assert OrderAccession.objects.get(order=corrected).case.parts.count() == 1
    found = [item for item in problems if view.phone or "sideways" in item]
    assert not found, "\n".join(found)
