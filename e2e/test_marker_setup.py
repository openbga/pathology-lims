"""Reference data setup from a seeded supervisor account, with and without scripting."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

CHOICES = "/reference-data/marker-choices/"
PANELS = "/reference-data/marker-panels/"
IHC = "Example antibody (E2E-IHC), revision 1"
ISH = "Example probe (E2E-ISH), revision 1"


def check_layout(page, view, where):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    if view.phone:
        problems = []
        check(page, where, problems)
        assert not problems, "\n".join(problems)


def open_form(page, name):
    page.get_by_role("link", name=name, exact=True).first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def check_help(page, scope, identifier, label):
    scope.get_by_role("button", name="Help", exact=True).press("Enter")
    guide = page.get_by_role("dialog", name="Page documentation")
    expect(guide.locator("[data-vr-documentation-id]").first).to_have_attribute(
        "data-vr-documentation-id", identifier
    )
    expect(guide.get_by_text(label, exact=True).first).to_be_visible()
    guide.get_by_role("button", name="Close documentation").press("Enter")
    expect(guide).to_be_hidden()


def add_marker(page, *, name, code, kind, clone="", supplier="", note=""):
    page.goto("/reference-data/stains/new/")
    expect(field(page, "Clone")).to_be_hidden()
    field(page, "Name").fill(name)
    field(page, "Code").fill(code)
    pick(field(page, "Kind"), label=kind)
    expect(field(page, "Clone")).to_be_visible()
    field(page, "Clone").fill(clone)
    field(page, "Supplier").fill(supplier)
    field(page, "Protocol note").fill(note)
    page.get_by_role("button", name="Create stain", exact=True).press("Enter")
    expect(page.get_by_text(f"{name} added.")).to_be_visible()


def test_supervisor_sets_up_result_choices_and_mixed_marker_panel(page: Page, demo, view: View):
    from accounts.models import User
    from catalog.models import MarkerPanel, Stain
    from catalog.selectors import current_revision
    from catalog.services import update_stain

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(CHOICES)
    choices = page.get_by_role("navigation", name="Reference data lists")
    expect(choices.get_by_role("link", name="Marker result choices")).to_have_attribute(
        "aria-current", "page"
    )
    check_layout(page, view, "marker result choices")

    dialog = open_form(page, "New marker result choice")
    expect(field(dialog, "Name")).to_be_focused()
    check_help(page, dialog, "catalog-marker-choice-form", "Order")
    field(dialog, "Name").fill("Example result wording")
    field(dialog, "Code").fill("e2e-result")
    field(dialog, "Order").fill("6")
    dialog.get_by_role("button", name="Create marker result choice").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Example result wording added.")).to_be_visible()
    expect(page.get_by_text("E2E-RESULT", exact=True).first).to_be_visible()

    dialog = open_form(page, "Edit marker result choice")
    field(dialog, "Name").fill("Revised example wording")
    field(dialog, "Active").uncheck()
    field(dialog, "Reason for change").fill("Synthetic choice retired")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Retired", exact=True).first).to_be_visible()
    page.get_by_role("link", name="Revision history").press("Enter")
    expect(page.get_by_text("Example result wording · Active · Order 6")).to_be_visible()
    expect(page.get_by_text("Revised example wording · Retired · Order 6")).to_be_visible()
    expect(page.get_by_text("Synthetic choice retired")).to_be_visible()
    check_layout(page, view, "choice history")

    add_marker(
        page,
        name="Example antibody",
        code="e2e-ihc",
        kind="Immunohistochemistry",
        clone="Example clone",
        supplier="Example supplier",
        note="Internal example note",
    )
    expect(page.get_by_text("Internal example note", exact=True)).to_be_visible()
    page.get_by_role("link", name="Revision 1").press("Enter")
    expect(page.get_by_text("Example clone", exact=True)).to_be_visible()
    expect(page.get_by_text("Example supplier", exact=True)).to_be_visible()
    add_marker(page, name="Example probe", code="e2e-ish", kind="In situ hybridization")

    page.goto(PANELS)
    expect(choices.get_by_role("link", name="Marker panels")).to_have_attribute(
        "aria-current", "page"
    )
    dialog = open_form(page, "New marker panel")
    expect(dialog.get_by_text("Immunohistochemistry", exact=True).first).to_be_visible()
    expect(dialog.get_by_text("In situ hybridization", exact=True).first).to_be_visible()
    check_help(page, dialog, "catalog-marker-panel-form", "Marker order")
    field(dialog, "Name").fill("Example mixed panel")
    field(dialog, "Code").fill("e2e-panel")
    field(dialog, IHC).fill("1")
    field(dialog, ISH).fill("1")
    dialog.get_by_role("button", name="Create marker panel").press("Enter")
    expect(dialog.get_by_text("Use each position only once.")).to_be_visible()
    expect(field(dialog, ISH)).to_be_focused()
    expect(field(dialog, "Name")).to_have_value("Example mixed panel")
    check_layout(page, view, "marker panel form with validation")
    field(dialog, IHC).fill("2")
    dialog.get_by_role("button", name="Create marker panel").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Example mixed panel added.")).to_be_visible()
    roster = page.get_by_role("table", name="Saved markers")
    expect(roster.get_by_role("row").nth(1)).to_contain_text(ISH)
    expect(roster.get_by_role("row").nth(2)).to_contain_text(IHC)
    expect(roster.get_by_role("row").nth(2)).to_contain_text("Immunohistochemistry")
    check_layout(page, view, "marker panel record")

    dialog = open_form(page, "Edit marker panel")
    expect(field(dialog, IHC)).to_have_value("2")
    actor = User.objects.get(username="demo_supervisor")
    stain = Stain.objects.get(code="E2E-IHC")
    old_pk = current_revision(stain).pk
    for active in (False, True):
        stain = update_stain(
            actor=actor,
            stain_id=stain.pk,
            expected_revision=stain.revision,
            reason="Synthetic availability change",
            is_active=active,
        )
    assert current_revision(stain).pk == old_pk
    field(dialog, "Reason for change").fill("Review the restored setup")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(
        dialog.get_by_text("The marker list changed. Reload and review the panel.")
    ).to_be_visible()
    expect(field(dialog, IHC)).to_have_value("2")
    expect(
        dialog.get_by_text("Active again. Review this marker before using the panel.")
    ).to_be_visible()

    panel = MarkerPanel.objects.get(code="E2E-PANEL")
    page.goto(reverse("catalog:marker-panel-detail", args=[panel.pk]))
    expect(page.get_by_text("Panel needs review", exact=True)).to_be_visible()
    dialog = open_form(page, "Edit marker panel")
    expect(field(dialog, IHC)).to_have_value("")
    field(dialog, IHC).fill("1")
    field(dialog, ISH).fill("2")
    field(dialog, "Confirm revised marker order").check()
    field(dialog, "Reason for change").fill("Confirmed the active marker and changed order")
    dialog.get_by_role("button", name="Save changes").press("Enter")
    expect(dialog).to_be_hidden()
    expect(roster.get_by_role("row").nth(1)).to_contain_text(IHC)

    page.get_by_role("link", name="Revision history").press("Enter")
    expect(page.get_by_text("Confirmed the active marker and changed order")).to_be_visible()
    revisions = page.get_by_role("region", name="Saved revisions").locator(".vr-history-item")
    expect(revisions.nth(0).get_by_role("link").first).to_have_text(ISH)
    expect(revisions.nth(1).get_by_role("link").first).to_have_text(IHC)
    check_layout(page, view, "marker panel history")
    assert not page.console_errors, page.console_errors


def test_stain_kind_change_keeps_details_until_cleared(page: Page, demo):
    from catalog.models import Stain

    sign_in(page, "demo_supervisor", demo.password)
    add_marker(
        page,
        name="Example reclassified stain",
        code="e2e-kind",
        kind="Immunohistochemistry",
        clone="Example clone A",
    )
    page.get_by_role("link", name="Edit stain").press("Enter")
    pick(field(page, "Kind"), label="Special stain")
    expect(field(page, "Clone")).to_have_value("Example clone A")
    field(page, "Reason for change").fill("Synthetic classification updated")
    page.get_by_role("button", name="Save changes").press("Enter")
    expect(
        page.get_by_text("Clear this field before choosing a kind other than IHC or ISH.")
    ).to_be_visible()
    field(page, "Clone").fill("")
    page.get_by_role("button", name="Save changes").press("Enter")
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(page.get_by_text("Clone", exact=True)).to_have_count(0)
    stain = Stain.objects.get(code="E2E-KIND")
    expect(page.get_by_role("link", name="Revision 1")).to_be_visible()
    page.goto(reverse("catalog:stain-revision", args=[stain.pk, 1]))
    expect(page.get_by_text("Example clone A")).to_be_visible()


def test_panel_creation_has_a_no_script_page(browser, browser_context_args, demo):
    from accounts.models import User
    from catalog.services import create_stain

    create_stain(
        actor=User.objects.get(username="demo_supervisor"),
        name="Example probe",
        code="E2E-ISH",
        kind="ish",
    )
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        page = context.new_page()
        sign_in(page, "demo_supervisor", demo.password)
        page.goto(f"{PANELS}new/")
        expect(page.get_by_role("heading", level=1, name="New marker panel")).to_be_visible()
        field(page, "Name").fill("Example no-script panel")
        field(page, "Code").fill("E2E-NOSCRIPT")
        field(page, ISH).fill("1")
        page.get_by_role("button", name="Create marker panel").press("Enter")
        expect(page.get_by_text("Example no-script panel added.")).to_be_visible()
        expect(page.get_by_role("link", name=re.compile(r"^Example probe"))).to_be_visible()
    finally:
        context.close()
