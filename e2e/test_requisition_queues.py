"""Follow the dashboard's counts to the case and change the work target in either theme."""

import re

import pytest
from conftest import View
from helpers import field, sign_in, sign_out
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total
from test_documentation import help_article, open_help
from test_keyboard_focus import assert_focus_ring
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def check_help(page, article, dialog=None):
    if dialog is None:
        open_help(page)
    else:
        dialog.locator("[data-vr-documentation-toggle]").press("Enter")
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", article)
    panel = page.locator("#vr-documentation")
    panel.get_by_role("button", name="Close documentation", exact=True).press("Enter")
    expect(panel).to_be_hidden()


def check_layout(page, view, where):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if view.phone:
        problems = []
        check(page, where, problems)
        assert not problems


def open_list(page, view, key, count, title, article):
    figure = page.locator(f'[data-figure="{key}"]')
    assert figure_count(figure) == count
    expect(figure).to_contain_text("demonstration record")
    assert_focus_ring(figure)
    figure.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    assert list_total(page) == count
    check_layout(page, view, title)
    check_help(page, f"requisitions-{article}")


def open_first_case(page, anchor):
    link = page.get_by_role("table").get_by_role("link").and_(page.locator("tbody a")).first
    assert_focus_ring(link)
    link.press("Enter")
    expect(page).to_have_url(re.compile(f"#{anchor}$"))
    expect(page.locator(f"#{anchor}")).to_be_visible()


def test_follow_up_and_limit(page: Page, demo, view: View):
    sign_in(page, "demo_client_services", demo.password)
    check_help(page, "core-dashboard")
    expect(page.locator('[data-figure="open_deficiencies"]')).to_contain_text("2 holding")
    page.get_by_role("button", name="Queue definitions").press("Enter")
    definitions = page.get_by_role("dialog", name="Queue definitions")
    expect(definitions).to_be_focused()
    holding = definitions.get_by_role("link", name="2 holding")
    assert_focus_ring(holding)
    holding.press("Enter")
    expect(page).to_have_url(re.compile(r"/deficiencies/\?holding=yes$"))
    assert list_total(page) == 2
    expect(page.get_by_role("cell", name="On hold")).to_have_count(2)

    page.goto("/")
    open_list(page, view, "open_deficiencies", 3, "Deficiencies", "deficiencies")
    expect(page.get_by_role("cell", name="Administrative")).to_have_count(1)
    open_first_case(page, "requisition-deficiencies")
    expect(page.get_by_role("link", name="Record decision").first).to_be_visible()

    page.goto("/")
    open_list(page, view, "oral_requests_past_limit", 1, "Oral requests", "oral-requests")
    expect(page.get_by_role("cell", name="Past limit")).to_be_visible()
    tabs = page.get_by_role("navigation", name="Requisition follow-up")
    tabs.get_by_role("link", name="Oral requests").press("Enter")
    expect(page).to_have_url(re.compile(r"/cases/oral-requests/$"))
    assert list_total(page) == 2
    expect(page.get_by_role("cell", name="Pending")).to_be_visible()
    open_first_case(page, "oral-request")
    expect(page.get_by_role("link", name="Record solicitation")).to_be_visible()
    expect(page.get_by_role("link", name="Attach written authorization")).to_be_visible()
    sign_out(page, who=r"^(Demo |Account)")

    sign_in(page, "demo_supervisor", demo.password)
    open_list(page, view, "requisition_holds", 2, "Requisition holds", "holds")
    open_first_case(page, "requisition-deficiencies")
    expect(page.locator("#requisition-deficiencies")).to_contain_text("On hold")
    sign_out(page, who=r"^(Demo |Account)")

    sign_in(page, "demo_admin", demo.password)
    page.goto("/lab/profile/")
    check_layout(page, view, "Laboratory profile")
    check_help(page, "core-lab-profile")
    edit = page.get_by_role("link", name="Edit oral authorization limit", exact=True)
    assert_focus_ring(edit)
    edit.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    limit = field(dialog, "Oral authorization limit")
    expect(limit).to_be_focused()
    expect(limit).to_have_value("1")
    check_help(page, "core-lab-oral-limit-form", dialog)
    limit.fill("0")
    reason = field(dialog, "Reason")
    reason.fill("Review the follow-up target.")
    save = dialog.get_by_role("button", name="Save changes")
    save.press("Enter")
    expect(limit).to_have_attribute("aria-invalid", "true")
    expect(limit).to_be_focused()
    expect(reason).to_have_value("Review the follow-up target.")
    check_layout(page, view, "Edit oral authorization limit")
    limit.fill("")
    save.press("Enter")
    expect(page.get_by_text("Oral authorization limit cleared.")).to_be_visible()
    page.goto("/?role=client_services")
    expect(page.locator('[data-figure="oral_requests_past_limit"]')).to_have_count(0)
    page.goto("/cases/oral-requests/?limit=over")
    expect(page.get_by_text("These filters cannot be applied")).to_be_visible()
    page.goto("/cases/oral-requests/")
    assert list_total(page) == 2
    assert page.console_errors == []
