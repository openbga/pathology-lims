"""Selected and changed gynecologic cases through the shared staff form surfaces."""

import re

import pytest
from django.urls import reverse
from helpers import check_direct_form_dialog, field, native_select, pick
from playwright.sync_api import expect
from test_phone_layout import PHONES, check
from test_requisition_queues import check_help

from cases.models import Case
from cytology.primary import primary_state

pytestmark = pytest.mark.django_db(transaction=True)

RESCREEN_DIALOGS = {"cytology:rescreen-action", "cytology:rescreen-policy"}


def demo_case(number):
    return Case.objects.get(is_demonstration=True, submitter_reference=f"DEMO-REQ-{number}")


def test_independent_rescreen_from_waiting_to_case_history(page, sign_in_as, view):
    sign_in_as("supervisor")
    case = demo_case("023")
    target = reverse("cytology:rescreen", args=[case.pk])
    page.goto(reverse("cytology:rescreening", query={"queue": "waiting"}))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    page.get_by_role("rowheader", name=case.number).get_by_role("link").press("Enter")
    expect(page).to_have_url(re.compile(re.escape(target) + "$"))
    expect(page.get_by_role("heading", name="Gynecologic rescreening", level=1)).to_be_visible()
    expect(page.get_by_text("Awaiting independent rescreen", exact=True)).to_be_visible()
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])
        check(page, "Gynecologic rescreening", problems)
    check_direct_form_dialog(
        page,
        reverse("cytology:rescreen-action", args=[case.pk, "rescreen"]),
        title="Record rescreen",
        destination=target,
    )
    opener = page.get_by_role("link", name="Record rescreen", exact=True)
    if view.phone:
        expect(opener).to_have_css("position", "fixed")
    opener.press("Enter")
    dialog = page.get_by_role("dialog", name="Record rescreen")
    expect(field(dialog, "Interpretation")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()

    opener.press("Enter")
    interpretation = field(dialog, "Interpretation")
    expect(native_select(interpretation)).to_have_value("")
    expect(interpretation).to_be_focused()
    submit = dialog.get_by_role("button", name="Record rescreen", exact=True)
    submit.press("Enter")
    expect(dialog.get_by_text("This field is required.", exact=True).first).to_be_visible()
    expect(interpretation).to_be_focused()
    if view.phone:
        page.set_viewport_size(PHONES[1])
        check(page, "Rescreen form validation", problems)
    pick(interpretation, str(primary_state(case.pk).effective_interpretation_id))
    submit.press("Enter")
    expect(page.get_by_text("Rescreen recorded.", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", name="Rescreen entry 1 (current)")).to_be_visible()

    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Gynecologic rescreening", exact=True).press("Enter")
    check_help(page, "cytology-rescreen")
    correction = page.get_by_role("link", name="Correct rescreen", exact=True)
    expect(correction).to_be_visible()
    correction.press("Enter")
    check_help(
        page, "cytology-rescreen-correct", page.get_by_role("dialog", name="Correct rescreen")
    )
    assert not problems, problems
    assert not page.console_errors


def test_admin_can_open_and_cancel_the_rescreening_policy_dialog(page, sign_in_as, view):
    sign_in_as("admin")
    check_direct_form_dialog(
        page,
        reverse("cytology:rescreen-policy"),
        title="Rescreening policy",
        destination=reverse("lab-profile"),
        primary="Save policy",
    )
    assert not page.console_errors


def test_supervisory_decision_with_native_correction(page, sign_in_as, view, live_server):
    sign_in_as("pathologist")
    case = demo_case("024")
    page.goto(reverse("cytology:rescreening", query={"queue": "changed"}))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    page.get_by_role("rowheader", name=case.number).get_by_role("link").press("Enter")
    expect(page.get_by_text("Awaiting supervisory decision", exact=True)).to_be_visible()
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])
        check(page, "Rescreen awaiting decision", problems)
    page.get_by_role("link", name="Record decision", exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name="Record decision")
    check_help(page, "cytology-rescreen-decide", dialog)
    pick(field(dialog, "Interpretation"), index=1)
    field(dialog, "Reason").fill("Example decision from the browser.")
    dialog.get_by_role("button", name="Record decision", exact=True).press("Enter")
    expect(page.get_by_text("Decision recorded.", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Decision entry 1 (current)")).to_be_visible()
    expect(page.get_by_text("1 · Decision recorded", exact=True)).to_be_visible()

    with page.context.browser.new_context(
        base_url=live_server.url,
        color_scheme=view.theme,
        java_script_enabled=False,
        storage_state=page.context.storage_state(),
        viewport=view.viewport,
    ) as context:
        native = context.new_page()
        native.goto(reverse("cases:detail", args=[case.pk]))
        native.get_by_role("link", name="Gynecologic rescreening", exact=True).press("Enter")
        native.get_by_role("link", name="Correct decision", exact=True).press("Enter")
        expect(native.get_by_role("heading", name="Correct decision", level=1)).to_be_visible()
        field(native, "Interpretation").select_option(index=2)
        field(native, "Reason").fill("Example correction in the native form.")
        native.get_by_role("button", name="Correct decision", exact=True).press("Enter")
        expect(native.get_by_role("heading", name="Decision entry 2 (current)")).to_be_visible()
        expect(native.get_by_text("2 · Decision corrected", exact=True)).to_be_visible()
        expect(native.get_by_text("Example decision from the browser.", exact=True)).to_be_visible()
        expect(
            native.get_by_text("Example correction in the native form.", exact=True)
        ).to_be_visible()
    assert not problems, problems
    assert not page.console_errors
