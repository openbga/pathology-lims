"""Paper receipts after an outage, on the demonstration's synthetic data: a supervisor enters a line
twice and sees the earlier match, accessions a case from a receipt, resolves a conflict and closes
the list against the paper count. At phone and desktop widths."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check

from accounts.models import User
from cases.days import laboratory_zone
from core.lookups import staff_label
from outages import services
from outages.models import Outage, Outcome, PaperReceipt

pytestmark = pytest.mark.django_db(transaction=True)

OUTAGE_DIALOGS = {
    "outages:open",
    "outages:correct",
    "outages:close",
    "outages:reopen",
    "outages:receipt-enter",
    "outages:receipt-correct",
    "outages:receipt-match",
    "outages:receipt-confirm",
    "outages:receipt-without-case",
}


def dialog_of(page: Page, title: str):
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def test_a_paper_log_is_matched_and_closed(page: Page, demo, view: View):
    problems = []
    outage = Outage.objects.get()
    receipts = {row.number: row for row in PaperReceipt.objects.select_related("case")}
    first, second, third = (receipts[f"DEMO-T-00{n}"] for n in (1, 2, 3))
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/outages/")
    check(page, "outages", problems)
    page.get_by_role("link", name=str(outage), exact=True).click()
    expect(page.get_by_text("The list cannot be closed yet")).to_be_visible()
    check(page, "outage", problems)
    open_help(page)
    assert help_id(page) == "outages-outage"
    page.keyboard.press("Escape")

    # The same number again shows its match and saves nothing.
    page.get_by_role("link", name="Enter receipt").first.click()
    dialog = dialog_of(page, "Enter receipt")
    field(dialog, "Temporary number").fill("demo-t-001")
    pick(field(dialog, "Received by"), label=staff_label(first.received_by))
    field(dialog, "Received").fill(
        first.received_at.astimezone(laboratory_zone()).strftime("%Y-%m-%d %H:%M")
    )
    check(page, "enter receipt", problems)
    dialog.get_by_role("button", name="Enter receipt", exact=True).click()
    expect(dialog.get_by_text("Already entered")).to_be_visible()
    expect(dialog.get_by_role("link", name=first.case.number)).to_be_visible()
    expect(field(dialog, "Temporary number")).to_have_value("demo-t-001")
    check(page, "repeated receipt", problems)
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(dialog).to_be_hidden()
    assert PaperReceipt.objects.count() == 3

    # The accession form of the unmatched receipt keeps the paper's receiver and time.
    page.get_by_role("link", name="DEMO-T-003", exact=True).click()
    check(page, "unmatched receipt", problems)
    page.get_by_role("link", name="Accession case", exact=True).click()
    pick(field(page, "Client organization"), label=first.case.client.name)
    page.get_by_role("button", name="Continue").click()
    main = page.get_by_role("main")
    expect(page.get_by_text("Paper receipt DEMO-T-003").first).to_be_visible()
    expect(main.get_by_text("From the paper receipt. Correct it there.")).to_have_count(2)
    expect(field(main, "Received")).to_be_disabled()
    check(page, "accession from a receipt", problems)
    page.get_by_role("link", name="Cancel", exact=True).click()
    page.get_by_role("link", name="Record without a case", exact=True).click()
    dialog = dialog_of(page, "Record without a case")
    dialog.get_by_label("On the paper log, and no case is needed").check()
    field(dialog, "Reason").fill("Returned to the sender unopened.")
    check(page, "without a case", problems)
    dialog.get_by_role("button", name="Record without a case", exact=True).click()
    expect(page.get_by_text("Returned to the sender unopened.")).to_be_visible()

    # Each receipt of the shared case is confirmed; then the count must agree.
    for row in (first, second):
        page.goto(reverse("outages:receipt", args=[row.pk]))
        expect(page.get_by_text("Another paper receipt names the same case")).to_be_visible()
        check(page, "conflict", problems)
        page.get_by_role("link", name="Confirm match", exact=True).click()
        dialog = dialog_of(page, "Confirm match")
        field(dialog, "Reason").fill("Two containers of one case.")
        dialog.get_by_role("button", name="Confirm match", exact=True).click()
        expect(page.get_by_text("Match confirmed.")).to_be_visible()
        expect(page.get_by_text("Another paper receipt names the same case")).to_have_count(0)
    page.goto(reverse("outages:outage", args=[outage.pk]))
    page.get_by_role("link", name="Close list", exact=True).click()
    dialog = dialog_of(page, "Close list")
    total = field(dialog, "Receipts on the paper log")
    total.fill("4")
    dialog.get_by_role("button", name="Close list", exact=True).click()
    expect(dialog.get_by_text(re.compile("and you counted 4"))).to_be_visible()
    expect(total).to_have_value("4")
    total.fill("3")
    dialog.get_by_role("button", name="Close list", exact=True).click()
    expect(page.get_by_text("counted 3 receipts on the paper log")).to_be_visible()
    expect(page.get_by_role("link", name="Enter receipt")).to_have_count(0)
    check(page, "closed outage", problems)
    third.refresh_from_db()
    assert third.outcome == Outcome.NO_CASE
    assert page.console_errors == []
    # Finger targets are a phone's; every width must fit without scrolling sideways.
    found = [item for item in problems if view.phone or "sideways" in item]
    assert not found, "\n".join(found)


def test_every_outage_form_opens_as_a_dialog_and_cancel_leaves_it(page: Page, demo):
    supervisor = User.objects.get(username="demo_supervisor")
    outage = Outage.objects.get()
    receipt = PaperReceipt.objects.get(number="DEMO-T-001")
    closed = services.open_outage(
        actor=supervisor, started_at=outage.started_at, ended_at=outage.ended_at
    )
    services.close_outage(actor=supervisor, outage_id=closed.pk, expected_revision=1, paper_total=0)
    sign_in(page, "demo_supervisor", demo.password)
    listed = reverse("outages:list")
    on_outage = reverse("outages:outage", args=[outage.pk])
    on_receipt = reverse("outages:receipt", args=[receipt.pk])
    forms = (
        ("open", None, "New outage list", listed),
        ("correct", outage.pk, "Correct period", on_outage),
        ("close", outage.pk, "Close list", on_outage),
        ("reopen", closed.pk, "Reopen list", reverse("outages:outage", args=[closed.pk])),
        ("receipt-enter", outage.pk, "Enter receipt", on_outage),
        ("receipt-correct", receipt.pk, "Correct details", on_receipt),
        ("receipt-match", receipt.pk, "Correct match", on_receipt),
        ("receipt-confirm", receipt.pk, "Confirm match", on_receipt),
        ("receipt-without-case", receipt.pk, "Record without a case", on_receipt),
    )
    assert {f"outages:{name}" for name, *_ in forms} == OUTAGE_DIALOGS
    for name, pk, title, destination in forms:
        path = reverse(f"outages:{name}", args=[pk] if pk else [])
        check_direct_form_dialog(page, path, title=title, destination=destination, primary=title)
    assert page.console_errors == []
