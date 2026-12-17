"""The seeded supervisor manages client-visible wording in both themes and at both widths."""

import pytest
from conftest import Lab, View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Browser, Locator, Page, expect
from test_phone_layout import check

from reports.models import AmendmentCategory, ReportVersion

pytestmark = pytest.mark.django_db(transaction=True)


def read_help(page: Page, scope: Page | Locator, title: str, task: str):
    button = scope.get_by_role("button", name="Help", exact=True)
    button.press("Enter")
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(help_panel.get_by_role("heading", name=task, exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    expect(button).to_be_focused()


def test_supervisor_creates_and_retires_an_amendment_category(page: Page, view: View, sign_in_as):
    sign_in_as("supervisor")
    if view.phone:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).click()
    nav = page.locator("#vr-nav")
    nav.get_by_role("link", name="Amendment categories", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Amendment categories")).to_be_visible()
    expect(page.get_by_role("link", name="Diagnosis corrected", exact=True)).to_be_visible()
    read_help(page, page, "Amendment categories", "Find a category")

    problems = []
    if view.phone:
        check(page, "amendment category list", problems)
    create = page.get_by_role("link", name="New amendment category", exact=True).first
    create.press("Enter")
    form = page.get_by_role("dialog", name="New amendment category")
    expect(field(form, "Name")).to_be_focused()
    expect(form.get_by_text("Clients can see this wording.", exact=False)).to_be_visible()
    expect(form.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    read_help(page, form, "Amendment category form", "Add a category")
    page.keyboard.press("Escape")
    expect(form).to_be_hidden()
    expect(create).to_be_focused()
    if view.phone:
        assert create.bounding_box()["height"] >= 44

    create.press("Enter")
    expect(field(form, "Name")).to_be_focused()
    if view.phone:
        check(page, "new amendment category dialog", problems)
    field(form, "Code").fill("scenario-site")
    form.get_by_role("button", name="Create amendment category", exact=True).click()
    expect(form.get_by_role("alert")).to_contain_text("Check the highlighted field below.")
    expect(form.get_by_text("This field is required.", exact=True)).to_be_visible()
    expect(field(form, "Name")).to_have_attribute("aria-invalid", "true")
    expect(field(form, "Name")).to_be_focused()
    expect(field(form, "Code")).to_have_value("scenario-site")
    field(form, "Name").fill("Specimen description corrected")
    form.get_by_role("button", name="Create amendment category", exact=True).click()
    expect(form).to_be_hidden()
    expect(
        page.get_by_role("heading", level=1, name="Specimen description corrected")
    ).to_be_visible()
    read_help(page, page, "Amendment category", "Check the current category")

    edit = page.get_by_role("link", name="Edit amendment category", exact=True)
    if view.phone:
        check(page, "amendment category record", problems)
    edit.press("Enter")
    edit_form = page.get_by_role("dialog", name="Edit Specimen description corrected")
    expect(field(edit_form, "Name")).to_be_focused()
    expect(edit_form.get_by_text("SCENARIO-SITE", exact=True)).to_be_visible()
    expect(edit_form.get_by_text("It stays fixed after creation.", exact=False)).to_be_visible()
    if view.phone:
        check(page, "edit amendment category dialog", problems)
    field(edit_form, "Name").fill("Specimen site description corrected")
    edit_form.get_by_label("Active", exact=True).uncheck()
    field(edit_form, "Reason for change").fill("Replaced by the collection details category.")
    edit_form.get_by_role("button", name="Save changes", exact=True).click()
    expect(edit_form).to_be_hidden()
    expect(
        page.get_by_role("heading", level=1, name="Specimen site description corrected")
    ).to_be_visible()
    expect(
        page.get_by_text("Replaced by the collection details category.", exact=True)
    ).to_be_visible()
    expect(page.get_by_text("This amendment category is retired.", exact=False)).to_be_visible()

    list_url = reverse("catalog:amendment-category-list")
    page.goto(list_url, wait_until="domcontentloaded")
    expect(page.get_by_role("link", name="Specimen site description corrected")).to_be_visible()
    page.goto(reverse("catalog:amendment-category-list", query={"active": "yes"}))
    expect(page.get_by_role("link", name="Diagnosis corrected", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Specimen site description corrected")).to_have_count(0)
    page.goto(reverse("catalog:amendment-category-list", query={"active": "no"}))
    expect(page.get_by_role("link", name="Specimen site description corrected")).to_be_visible()
    page.goto(reverse("catalog:amendment-category-list", query={"q": "No matching example"}))
    expect(page.get_by_text("No amendment categories match these filters")).to_be_visible()
    page.get_by_role("link", name="Clear filters").click()
    expect(page.get_by_role("link", name="Diagnosis corrected", exact=True)).to_be_visible()
    assert not ReportVersion.objects.exists()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not problems, "\n".join(problems)
    assert not page.console_errors


def test_category_forms_have_a_server_rendered_fallback(
    browser: Browser, browser_context_args, demo: Lab
):
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_supervisor", demo.password)
        page.goto(reverse("catalog:amendment-category-list"))
        seeded = AmendmentCategory.objects.get(code="DEMO-DIAGNOSIS")
        page.get_by_role("link", name=seeded.name, exact=True).click()
        page.get_by_role("link", name="Edit amendment category", exact=True).click()
        expect(page.get_by_role("heading", level=1, name=f"Edit {seeded.name}")).to_be_visible()
        expect(page.get_by_role("dialog")).to_have_count(0)
        field(page, "Name").fill("Diagnostic wording corrected")
        field(page, "Reason for change").fill("Clarify wording in the demonstration.")
        page.get_by_role("button", name="Save changes", exact=True).click()
        expect(
            page.get_by_role("heading", level=1, name="Diagnostic wording corrected")
        ).to_be_visible()
        assert seeded.revisions.get(revision=1).name == "Diagnosis corrected"
