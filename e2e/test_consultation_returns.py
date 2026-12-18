"""Staff can review and record outside shipments with keyboard or without JavaScript."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_report_addenda import check_layout

from cases.days import laboratory_date
from cases.models import Case
from cases.tests.conftest import PASSWORD
from consultations.models import ReturnBatch
from consultations.tests.arrivals import MARKING
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import *  # noqa: F403 - receipt fixtures and underlying case fixtures
from consultations.tests.return_helpers import cancel
from consultations.tests.return_helpers import mixed as mixed
from consultations.tests.return_helpers import outside as outside
from custody.models import Action, CustodyEvent

pytestmark = pytest.mark.django_db(transaction=True)
CONFIRM = "I confirm this location is for the referring laboratory."
CONSULTATION_RETURN_DIALOGS = {
    "consultation_returns:select",
    "consultation_returns:review",
    "consultation_returns:correct",
    "consultation_returns:void",
}


def inventory_url(case):
    return reverse("consultation_returns:inventory", args=[case.pk])


def test_review_and_record_partial_return_with_keyboard(page, view, mixed, supervisor, outside):
    cancel(supervisor, mixed)
    mixed = Case.objects.select_related("client", "patient").get(pk=mixed.pk)
    sign_in(page, supervisor.username, PASSWORD)
    page.goto(reverse("cases:detail", args=[mixed.pk]))
    entry = page.get_by_role("link", name="Outside material returns", exact=True)
    expect(entry).to_have_attribute("href", inventory_url(mixed))
    entry.press("Enter")
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", level=1, name="Outside material returns")).to_be_visible()
    expect(main.get_by_text("No returns recorded", exact=True)).to_be_visible()
    expect(main.get_by_text("Still owed", exact=True)).to_have_count(4)
    table = main.get_by_role("table", name="Received material")
    assert table.get_by_role("rowheader").count() == 3
    record = main.get_by_role("link", name="Record outside material return", exact=True)
    check_layout(page, view, "Outside material returns", primary=record)
    assert_focus_ring(record)
    open_help(page)
    assert help_id(page) == "consultations-return-inventory"
    page.get_by_role("button", name="Close documentation").press("Enter")

    inventory = inventory_url(mixed)
    select = reverse("consultation_returns:select", args=[mixed.pk])
    review = reverse("consultation_returns:review", args=[mixed.pk])
    check_direct_form_dialog(
        page, select, title="Record outside material return", destination=inventory
    )
    # Opening the review URL without a selection starts at the selection form.
    check_direct_form_dialog(
        page, review, title="Record outside material return", destination=inventory
    )

    dialog = page.get_by_role("dialog", name="Record outside material return")
    confirm = page.get_by_role("dialog", name="Review outside material return")

    def review_selection():
        record.press("Enter")
        expect(dialog).to_be_visible()
        checkbox = dialog.get_by_role("checkbox").first
        expect(checkbox).to_be_focused()
        checkbox.press("Space")
        pick(field(dialog, "Outside location"), label=str(outside))
        dialog.get_by_role("button", name="Review outside material return").press("Enter")
        expect(confirm.locator(":focus")).to_be_visible()

    review_selection()
    confirm.get_by_role("link", name="Cancel", exact=True).press("Enter")
    page.get_by_role("button", name="Discard changes", exact=True).press("Enter")
    expect(confirm).to_be_hidden()
    expect(page).to_have_url(inventory)
    expect(record).to_be_focused()
    assert not ReturnBatch.objects.exists()
    review_selection()
    selected = confirm.get_by_role("table", name="Selected received items")
    expect(selected.get_by_role("rowheader")).to_have_count(1)
    expect(confirm.get_by_role("region", name="Return destination")).to_contain_text(str(outside))
    expect(confirm).to_contain_text(mixed.client.name)
    expect(confirm).not_to_contain_text(MARKING.strip())
    expect(confirm.locator("[data-vr-kept]")).to_have_count(0)
    confirm.locator("[data-vr-documentation-toggle]").click()
    assert help_id(page) == "consultations-return-record"
    page.get_by_role("button", name="Close documentation").press("Enter")

    field(confirm, "Return date").fill(laboratory_date(timezone.now()).isoformat())
    carrier = field(confirm, "Carrier")
    carrier.fill("Example keyboard carrier")
    expect(carrier).to_have_attribute("autocomplete", "off")
    submit = confirm.get_by_role("button", name="Record return", exact=True)
    submit.press("Enter")
    attestation = confirm.get_by_role("checkbox", name=re.compile(re.escape(CONFIRM)))
    expect(attestation).to_be_focused()
    expect(carrier).to_have_value("Example keyboard carrier")
    attestation.press("Space")
    submit.press("Enter")
    expect(confirm).to_be_hidden()
    expect(main.get_by_role("region", name="Recorded return 1")).to_contain_text(
        "Example keyboard carrier"
    )
    expect(table.get_by_text("Still owed", exact=True)).to_have_count(2)
    expect(main).not_to_contain_text("Example outside wording")
    expect(main).not_to_contain_text(mixed.patient.family_name)
    batch = ReturnBatch.objects.get()
    line = batch.lines.get()
    check_direct_form_dialog(
        page,
        reverse("consultation_returns:correct", args=[mixed.pk, batch.pk]),
        title="Correct return details",
        destination=inventory,
        primary="Save correction",
    )
    check_direct_form_dialog(
        page,
        reverse("consultation_returns:void", args=[mixed.pk, batch.pk]),
        title="Void mistaken return",
        destination=inventory,
        primary="Void return",
    )
    item = table.get_by_role("link", name=re.compile(r"^Custody history for")).first
    item.press("Enter")
    expect(main.get_by_role("heading", level=1, name="Custody history")).to_be_visible()
    expect(main.get_by_role("region", name="Current custody")).to_contain_text(str(outside))
    assert line.sent.received_by_id is None
    assert not page.console_errors


def test_return_correction_void_and_completion_without_scripts(
    browser, browser_context_args, mixed, supervisor, outside
):
    cancel(supervisor, mixed)
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        page = context.new_page()
        sign_in(page, supervisor.username, PASSWORD)
        page.goto(inventory_url(mixed))
        main = page.get_by_role("main")
        main.get_by_role("link", name="Record outside material return").click()
        for checkbox in main.get_by_role("checkbox").all():
            checkbox.check()
        field(main, "Outside location").select_option(str(outside.revisions.get().pk))
        main.get_by_role("button", name="Review outside material return").click()
        expect(
            main.get_by_role("heading", level=1, name="Review outside material return")
        ).to_be_visible()
        expect(
            main.get_by_role("table", name="Selected received items").get_by_role("rowheader")
        ).to_have_count(3)
        field(main, "Return date").fill(laboratory_date(timezone.now()).isoformat())
        field(main, "Carrier").fill("Example no-script carrier")
        main.get_by_role("checkbox", name=re.compile(re.escape(CONFIRM))).check()
        main.get_by_role("button", name="Record return", exact=True).click()
        expect(main.get_by_text("All received items returned", exact=True)).to_be_visible()

        main.get_by_role("link", name="Correct return details for return 1").click()
        expect(main.get_by_role("heading", level=1, name="Correct return details")).to_be_visible()
        field(main, "Carrier").fill("Example corrected carrier")
        field(main, "Reason").fill("Mistyped carrier.")
        main.get_by_role("button", name="Save correction").click()
        history = main.get_by_role("region", name="Recorded return 1")
        expect(history).to_contain_text("Example no-script carrier")
        expect(history).to_contain_text("Example corrected carrier")
        expect(history).to_contain_text("Mistyped carrier.")
        assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3

        main.get_by_role("link", name="Void mistaken return 1").click()
        expect(main.get_by_role("heading", level=1, name="Void mistaken return")).to_be_visible()
        field(main, "Reason").fill("Registered a shipment that did not occur.")
        main.get_by_role("button", name="Void return", exact=True).click()
        expect(history).to_contain_text("Return voided")
        expect(
            main.get_by_role("table", name="Received material").get_by_text("Still owed")
        ).to_have_count(3)
        assert CustodyEvent.objects.filter(action=Action.CORRECTED).count() == 3
        expect(main).not_to_contain_text(MARKING.strip())
    finally:
        context.close()
