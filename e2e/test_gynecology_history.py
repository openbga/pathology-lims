"""Read and correct synthetic gynecologic history in both layouts and both themes."""

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def demo_case():
    from accounts.models import User
    from cases.models import Case
    from cytology.gynecology import history_for_case, record_history

    case = Case.objects.get(is_demonstration=True, gynecology_workflow__isnull=False)
    actor = User.objects.get(username="demo_client_services")
    history = history_for_case(actor, case.pk)
    if history.current is None:
        record_history(
            actor=actor,
            case_id=case.pk,
            evidence=history.evidence,
            preparations={part.part_id: "liquid_based" for part in history.parts},
            prior_abnormal_reports="No",
        )
    return case


def test_gynecologic_history_correction(page: Page, demo, view: View):
    case = demo_case()
    answer = "First line of the synthetic answer.\n" + "a" * 300
    reason = "The second requisition page was supplied."
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/{case.pk}/")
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
        native.get_by_role("button", name="Add history field").click()
        expect(native.get_by_label("Prior biopsy")).to_have_value("Source supplied no answer.")
        native.get_by_label("History label").last.fill("Other local field")
        native.get_by_label("Reason for the correction").fill("Requisition reviewed again.")
        native.get_by_role("button", name="Save correction").click()
        panel = native.get_by_role("region", name="Gynecologic history", exact=True)
        expect(panel).to_contain_text("Source supplied no answer.")
        expect(panel).to_contain_text("Other local field")
    finally:
        context.close()
