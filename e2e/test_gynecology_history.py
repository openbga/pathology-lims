"""Read and correct synthetic gynecologic history in both layouts and both themes."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import check_direct_form_dialog, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

from cases.models import Case
from cytology.models import GynecologyHistory, GynecologyScreen

pytestmark = pytest.mark.django_db(transaction=True)

GYNECOLOGY_HISTORY_DIALOGS = {"cytology:gynecology-history"}


def demo_case():
    case = Case.objects.get(
        is_demonstration=True, gynecology_workflow__isnull=False, submitter_reference="DEMO-REQ-006"
    )
    assert not GynecologyScreen.objects.filter(case=case).exists()
    assert GynecologyHistory.objects.get(case=case).number == 1
    return case


def test_gynecologic_history_correction(page: Page, demo, view: View):
    case = demo_case()
    answer = "First line of the synthetic answer.\n" + "a" * 300
    reason = "The second requisition page was supplied."
    sign_in(page, "demo_client_services", demo.password)
    check_direct_form_dialog(
        page,
        reverse("cytology:gynecology-history", args=[case.pk]),
        title="Correct gynecologic history",
        destination=reverse("cases:detail", args=[case.pk]),
    )
    page.goto(f"/cases/{case.pk}/")
    toc = page.get_by_role("navigation", name="On this page")
    toc.get_by_role("link", name="Gynecologic history", exact=True).click()
    expect(page).to_have_url(re.compile(r"#gynecologic-history-heading$"))
    expect(page.get_by_role("heading", name="Gynecologic history", exact=True)).to_be_in_viewport()
    panel = page.get_by_role("region", name="Gynecologic history", exact=True)
    expect(panel.get_by_text("Current entry")).to_be_visible()
    expect(panel.get_by_text("Liquid-based", exact=True)).to_be_visible()
    problems = []
    if view.phone:
        check(page, "gynecologic case", problems)

    opener = panel.get_by_role("link", name="Correct gynecologic history")
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Correct gynecologic history")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Help", exact=True).click()
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel.get_by_role("heading", name="Remove an additional answer")).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    field = dialog.get_by_label("Prior treatment")
    field.fill(answer)
    rows = dialog.get_by_label("History label")
    row_count = rows.count()
    dialog.get_by_role("button", name="Add history field").click()
    expect(rows).to_have_count(row_count + 1)
    expect(rows.last).to_be_focused()
    rows.last.fill("Supplemental item")
    dialog.get_by_label("History answer").last.fill("No")
    expect(field).to_have_value(answer)
    if view.phone:
        check(page, "gynecologic history editor", problems)

    dialog.get_by_role("button", name="Save correction").click()
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    reason_field = dialog.get_by_label("Reason for the correction")
    expect(reason_field).to_be_focused()
    expect(field).to_have_value(answer)
    reason_field.fill(reason)
    rows.last.clear()
    dialog.get_by_role("button", name="Save correction").click()
    expect(
        dialog.get_by_role("alert").get_by_text("Check the history fields below.")
    ).to_be_visible()
    expect(dialog.get_by_text("Give the history field a label.")).to_be_visible()
    expect(rows.last).to_be_focused()
    expect(dialog.get_by_label("History answer").last).to_have_value("No")
    expect(reason_field).to_have_value(reason)
    rows.last.fill("Supplemental item")
    dialog.get_by_role("button", name="Save correction").click()
    expect(dialog).to_be_hidden()
    expect(panel).to_contain_text("First line of the synthetic answer.")
    expect(panel).to_contain_text("Supplemental item")
    expect(panel).to_contain_text(reason)
    page.get_by_text("Earlier gynecologic history", exact=True).click()
    expect(page.get_by_role("heading", name="Original entry")).to_be_visible()
    expect(page.get_by_text(reason, exact=True)).to_have_count(1)
    if view.phone:
        check(page, "corrected gynecologic case", problems)
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert not problems, "\n".join(problems)


def test_gynecologic_history_no_script(page: Page, browser, live_server, demo):
    case = demo_case()
    original = GynecologyHistory.objects.get(case=case)
    sign_in(page, "demo_client_services", demo.password)
    context = browser.new_context(
        java_script_enabled=False,
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
    )
    try:
        native = context.new_page()
        native.goto(f"/cases/{case.pk}/")
        native.get_by_role("link", name="Correct gynecologic history").click()
        expect(native.get_by_role("heading", level=1)).to_have_text("Correct gynecologic history")
        native.get_by_label("Prior biopsy").fill("Source supplied no answer.")
        first = native.get_by_role("group", name="Other history 1", exact=True)
        first.get_by_label("History label").clear()
        first.get_by_label("History answer").fill("Synthetic partial answer")
        first.get_by_role("checkbox", name="Remove").check()
        native.get_by_role("button", name="Add history field").click()
        expect(native.get_by_label("Prior biopsy")).to_have_value("Source supplied no answer.")
        expect(first.get_by_role("checkbox", name="Remove")).to_be_checked()
        expect(first.get_by_label("History answer")).to_have_value("Synthetic partial answer")
        last_label = native.get_by_label("History label").last
        last_answer = native.get_by_label("History answer").last
        last_answer.fill("Synthetic answer without a label")
        native.get_by_label("Reason for the correction").fill("Requisition reviewed again.")
        native.get_by_role("button", name="Save correction").click()
        expect(native.get_by_text("Give the history field a label.")).to_be_visible()
        expect(last_label).to_be_focused()
        expect(last_answer).to_have_value("Synthetic answer without a label")
        expect(first.get_by_role("checkbox", name="Remove")).to_be_checked()
        last_label.fill("Other local field")
        last_answer.clear()
        native.get_by_role("button", name="Save correction").click()
        panel = native.get_by_role("region", name="Gynecologic history", exact=True)
        expect(panel).to_contain_text("Source supplied no answer.")
        expect(panel).to_contain_text("Other local field")
        current = GynecologyHistory.objects.filter(case=case).latest("number")
        assert current.other_history == [
            *original.other_history[1:],
            {"label": "Other local field", "value": ""},
        ]
        assert current.previous.other_history == original.other_history
    finally:
        context.close()
