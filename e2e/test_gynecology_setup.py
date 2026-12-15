"""Keeper setup for gynecologic choices and personal release authority."""

import helpers
import pytest
from conftest import View, demo_password
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_marker_setup import check_help, check_layout, open_form
from test_phone_layout import PHONES

from accounts.models import User
from catalog.models import GynecologyChoice

pytestmark = pytest.mark.django_db(transaction=True)

CHOICES = "/reference-data/gynecology-choices/"
AUTHORITY = "/reference-data/gynecology-authority/"
GYNECOLOGY_SETUP_DIALOGS = {
    "catalog:gynecology-choice-create",
    "catalog:gynecology-choice-edit",
    "catalog:gynecology-authority-grant",
    "catalog:gynecology-authority-withdraw",
}


@pytest.fixture
def unconfigured_lab(transactional_db):
    """Start before the first choice and grant, with just one eligible employee."""
    password = demo_password()
    make_user("demo_supervisor", password, "supervisor")
    make_user("demo_cytotechnologist", password, "cytotechnologist")
    return password


def test_supervisor_sets_choices_and_personal_release_authority(
    page: Page, unconfigured_lab, view: View
):
    person = User.objects.get(username="demo_cytotechnologist")
    name = person.get_full_name() or person.get_username()
    sign_in(page, "demo_supervisor", unconfigured_lab)
    page.goto(CHOICES)
    tabs = page.get_by_role("navigation", name="Reference data lists")
    expect(tabs.get_by_role("link", name="Gynecologic choices")).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.get_by_text("No gynecologic choices yet")).to_be_visible()
    check_layout(page, view, "empty gynecologic choices")
    check_help(page, page, "catalog-gynecology-choice-list", "Search")

    helpers.check_direct_form_dialog(
        page,
        reverse("catalog:gynecology-choice-create"),
        title="New gynecologic choice",
        destination=CHOICES,
    )
    dialog = open_form(page, "New gynecologic choice")
    check_help(page, dialog, "catalog-gynecology-choice-form", "Wording")
    pick(field(dialog, "List"), label="Interpretation")
    field(dialog, "Wording").fill("Synthetic interpretation wording")
    field(dialog, "Code").fill("example-i")
    field(dialog, "Allow cytotechnologist release").press("Space")
    dialog.get_by_role("button", name="Create gynecologic choice").press("Enter")
    expect(dialog.get_by_text("Mark the interpretation Negative to allow release.")).to_be_visible()
    expect(field(dialog, "Allow cytotechnologist release")).to_be_focused()
    expect(field(dialog, "Wording")).to_have_value("Synthetic interpretation wording")
    field(dialog, "Negative").press("Space")
    dialog.get_by_role("button", name="Create gynecologic choice").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Synthetic interpretation wording added.")).to_be_visible()
    check_layout(page, view, "interpretation details")

    choice_id = GynecologyChoice.objects.get().pk
    helpers.check_direct_form_dialog(
        page,
        reverse("catalog:gynecology-choice-edit", args=[choice_id]),
        title="Edit gynecologic choice",
        destination=reverse("catalog:gynecology-choice-detail", args=[choice_id]),
    )
    dialog = open_form(page, "Edit gynecologic choice")
    field(dialog, "Active").press("Space")
    field(dialog, "Reason for change").fill("Synthetic choice retirement")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name="Revision history", exact=True).press("Enter")
    expect(page.get_by_text("Synthetic interpretation wording · Active · Order 0")).to_be_visible()
    expect(page.get_by_text("Synthetic interpretation wording · Retired · Order 0")).to_be_visible()
    expect(page.get_by_text("Synthetic choice retirement", exact=True)).to_be_visible()
    check_layout(page, view, "choice revision history")

    page.get_by_role("link", name="Gynecologic choices", exact=True).press("Enter")
    expect(page.locator(".vr-pagination .vr-count").first).to_contain_text("of 1 choice")
    page.get_by_role("link", name="Cytotechnologist release authority", exact=True).press("Enter")
    expect(page.locator(".vr-pagination .vr-count").first).to_contain_text("of 1 person")
    page.get_by_role("link", name=name, exact=True).press("Enter")
    check_layout(page, view, "authority details")
    authority_detail = reverse("catalog:gynecology-authority-detail", args=[person.pk])
    helpers.check_direct_form_dialog(
        page,
        reverse("catalog:gynecology-authority-grant", args=[person.pk]),
        title="Grant release authority",
        destination=authority_detail,
    )
    dialog = open_form(page, "Grant release authority")
    expect(field(dialog, "Reason for change")).to_be_focused()
    check_help(page, dialog, "catalog-gynecology-authority-form", "Reason for change")
    field(dialog, "Reason for change").fill("Synthetic reason for grant")
    dialog.get_by_role("button", name="Grant release authority").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Release authority granted.")).to_be_visible()
    expect(page.get_by_text("Synthetic reason for grant", exact=True)).to_be_visible()

    helpers.check_direct_form_dialog(
        page,
        reverse("catalog:gynecology-authority-withdraw", args=[person.pk]),
        title="Withdraw release authority",
        destination=authority_detail,
    )
    dialog = open_form(page, "Withdraw release authority")
    field(dialog, "Reason for change").fill("Synthetic reason for withdrawal")
    dialog.get_by_role("button", name="Withdraw release authority").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Release authority withdrawn.")).to_be_visible()
    expect(page.get_by_text("Synthetic reason for withdrawal", exact=True)).to_be_visible()
    check_layout(page, view, "authority after withdrawal")
    assert not page.console_errors, page.console_errors


def test_supervisor_marks_an_interpretation_for_correlation(
    page: Page, unconfigured_lab, view: View
):
    label = "High-grade or malignant"
    sign_in(page, "demo_supervisor", unconfigured_lab)
    page.goto(CHOICES)
    dialog = open_form(page, "New gynecologic choice")
    check_help(page, dialog, "catalog-gynecology-choice-form", label)
    pick(field(dialog, "List"), label="Interpretation")
    field(dialog, "Code").fill("example-c")
    field(dialog, "Wording").fill("Synthetic interpretation C")
    expect(field(dialog, label)).not_to_be_checked()
    field(dialog, "Negative").press("Space")
    field(dialog, "Allow cytotechnologist release").press("Tab")
    expect(field(dialog, label)).to_be_focused()
    field(dialog, label).press("Space")
    dialog.get_by_role("button", name="Create gynecologic choice").press("Enter")
    expect(dialog.get_by_text("Clear Negative and Allow cytotechnologist release")).to_be_visible()
    expect(field(dialog, label)).to_be_focused()
    expect(field(dialog, label)).to_be_checked()
    check_layout(page, view, "interpretation validation")
    field(dialog, "Negative").press("Space")
    dialog.get_by_role("button", name="Create gynecologic choice").press("Enter")
    expect(dialog).to_be_hidden()
    value = page.locator(".vr-facts > div").filter(has_text=label).locator("dd")
    expect(value).to_have_text("yes")
    check_help(page, page, "catalog-gynecology-choice-detail", label)
    check_layout(page, view, "marked interpretation")

    dialog = open_form(page, "Edit gynecologic choice")
    expect(field(dialog, label)).to_be_checked()
    field(dialog, label).press("Space")
    field(dialog, "Reason for change").fill("Synthetic classification change")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    expect(value).to_have_text("no")
    page.get_by_role("link", name="Revision history", exact=True).press("Enter")
    revisions = page.get_by_role("region", name="Saved revisions").locator(".vr-history-item")
    expect(revisions).to_have_count(2)
    expect(revisions.first).to_contain_text(f"{label} yes")
    expect(revisions.last).to_contain_text(f"{label} no")
    check_help(page, page, "catalog-gynecology-choice-history", label)
    check_layout(page, view, "interpretation revisions")
    assert not page.console_errors, page.console_errors


def test_supervisor_records_each_unsatisfactory_status_with_the_keyboard(
    page: Page, unconfigured_lab, view: View
):
    def check_sizes(where):
        for size in PHONES if view.phone else [{"width": 1280, "height": 860}]:
            page.set_viewport_size(size)
            check_layout(page, view, where)
        page.set_viewport_size(view.viewport)
        check_layout(page, view, where)

    label = "Unsatisfactory"
    sign_in(page, "demo_supervisor", unconfigured_lab)
    page.goto(CHOICES)
    dialog = open_form(page, "New gynecologic choice")
    check_help(page, dialog, "catalog-gynecology-choice-form", label)
    field(dialog, "List").press("i")
    field(dialog, "Code").fill("example-u")
    field(dialog, "Wording").fill("Synthetic interpretation U")
    field(dialog, "Negative").press("Space")
    status = field(dialog, label)
    field(dialog, "High-grade or malignant").press("Tab")
    expect(status).to_be_focused()
    expect(native_select(status)).to_have_value("")
    status.press("y")
    create = dialog.get_by_role("button", name="Create gynecologic choice")
    create.press("Enter")
    expect(dialog.get_by_text("To choose Yes for Unsatisfactory")).to_be_visible()
    expect(status).to_be_focused()
    expect(native_select(status)).to_have_value("yes")
    expect(field(dialog, "Wording")).to_have_value("Synthetic interpretation U")
    check_sizes("unsatisfactory validation")
    field(dialog, "Negative").press("Space")
    create.press("Enter")
    expect(dialog).to_be_hidden()
    value = page.locator(".vr-facts > div").filter(has_text=label).locator("dd")
    expect(value).to_have_text("Yes")
    check_help(page, page, "catalog-gynecology-choice-detail", label)
    check_sizes("unsatisfactory interpretation")

    for previous, next_value in (("Yes", "No"), ("No", "Unclassified")):
        dialog = open_form(page, "Edit gynecologic choice")
        status = field(dialog, label)
        expect(native_select(status)).to_have_value(previous.lower())
        status.press(next_value[0].lower())
        field(dialog, "Reason for change").fill(f"Synthetic change to {next_value}")
        check_sizes("unsatisfactory choice")
        dialog.get_by_role("button", name="Save changes").press("Enter")
        expect(dialog).to_be_hidden()
        expect(value).to_have_text(next_value)

    page.get_by_role("link", name="Revision history", exact=True).press("Enter")
    revisions = page.get_by_role("region", name="Saved revisions").locator(".vr-history-item")
    expect(revisions).to_have_count(3)
    for index, text in enumerate(("Yes", "No", "Unclassified")):
        expect(revisions.nth(index)).to_contain_text(f"Unsatisfactory {text}")
    check_help(page, page, "catalog-gynecology-choice-history", label)
    check_sizes("unsatisfactory revisions")
    assert not page.console_errors, page.console_errors


def test_settings_forms_work_without_javascript(browser, browser_context_args, unconfigured_lab):
    person = User.objects.get(username="demo_cytotechnologist")
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        page = context.new_page()
        sign_in(page, "demo_supervisor", unconfigured_lab)
        page.goto(reverse("catalog:gynecology-choice-create"))
        expect(page.get_by_role("heading", level=1, name="New gynecologic choice")).to_be_visible()
        field(page, "List").select_option("adequacy")
        field(page, "Code").fill("example-a")
        field(page, "Wording").fill("Synthetic adequacy wording")
        page.get_by_role("button", name="Create gynecologic choice").press("Enter")
        expect(page.get_by_text("Synthetic adequacy wording added.")).to_be_visible()

        page.goto(AUTHORITY)
        page.get_by_role("link", name=person.get_full_name() or person.get_username()).press(
            "Enter"
        )
        page.get_by_role("link", name="Grant release authority").press("Enter")
        expect(page.get_by_role("heading", level=1, name="Grant release authority")).to_be_visible()
        field(page, "Reason for change").fill("Synthetic no-script grant")
        page.get_by_role("button", name="Grant release authority").press("Enter")
        expect(page.get_by_text("Release authority granted.")).to_be_visible()
        expect(page.get_by_text("Synthetic no-script grant", exact=True)).to_be_visible()
    finally:
        context.close()
