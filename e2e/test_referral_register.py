"""The administrative referral register through the shared shell, forms and Help."""

import re

import pytest
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_marker_setup import check_help, check_layout, open_form

from accounts.models import User
from core.models import AuditEvent
from custody.services import create_location, update_location
from referrals.models import Laboratory

pytestmark = pytest.mark.django_db(transaction=True)

LIST = "/referrals/laboratories/"
NAME = "Example Fen Harbour Laboratory"
ADDRESS = "12 Synthetic Quay\nFen Harbour\nExample Region"
CREATE = "New referral laboratory"
EDIT = "Edit referral laboratory"


@pytest.fixture
def outside(demo):
    actor = User.objects.get(username="demo_supervisor")
    return create_location(actor=actor, code="E2E-FEN", name="Example Fen Harbour", kind="external")


def set_location(actor, location, **changes):
    values = {"name": location.name, "kind": location.kind, "is_active": location.is_active}
    return update_location(
        actor=actor,
        location_id=location.pk,
        expected_revision=location.revision,
        reason="Synthetic place review.",
        **(values | changes),
    )


def save(dialog, name="Save changes"):
    button = dialog.get_by_role("button", name=name, exact=True)
    if dialog.page.viewport_size["width"] < 576:
        assert button.bounding_box()["height"] >= 44
    button.press("Enter")


def test_supervisor_reviews_the_register_and_preserves_history(page, demo, outside, view):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(LIST)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    nav = page.locator(".vr-sidenav")
    if view.phone:
        menu = page.locator('.vr-thumbbar-btn[aria-controls="vr-nav"]')
        menu.click()
        expect(nav).to_be_focused()
    expect(nav.get_by_role("link", name="Referral laboratories")).to_have_attribute(
        "aria-current", "page"
    )
    if view.phone:
        page.keyboard.press("Escape")
        expect(nav).to_be_hidden()
        expect(menu).to_be_focused()
    check_help(page, page, "referrals-laboratory-list", "Status")

    dialog = open_form(page, CREATE)
    expect(field(dialog, "Name")).to_be_focused()
    check_help(page, dialog, "referrals-laboratory-form", "Outside location")
    field(dialog, "Name").fill(NAME)
    field(dialog, "Code").fill("e2e-harbour")
    pick(field(dialog, "Outside location"), label=f"{outside} · revision 1")
    save(dialog, "Create referral laboratory")
    expect(field(dialog, "Address")).to_be_focused()
    expect(field(dialog, "Name")).to_have_value(NAME)
    field(dialog, "Address").fill(ADDRESS)
    save(dialog, "Create referral laboratory")
    expect(dialog).to_be_hidden()

    expect(page.get_by_role("heading", name=NAME, level=1)).to_be_visible()
    check_help(page, page, "referrals-laboratory-detail", "Reviewed location")
    check_layout(page, view, "referral laboratory record")
    lab = Laboratory.objects.get(code="E2E-HARBOUR")
    actor = User.objects.get(username="demo_supervisor")
    assert lab.address == ADDRESS and lab.location_id == outside.pk

    dialog = open_form(page, EDIT)
    field(dialog, "Name").fill("Example unsaved laboratory spelling")
    field(dialog, "Reason for change").fill("Synthetic draft.")
    renamed = set_location(actor, outside, name="Example Updated Fen Harbour")
    save(dialog)
    expect(dialog.get_by_role("link", name="Reload this form")).to_be_visible()
    expect(field(dialog, "Name")).to_have_value("Example unsaved laboratory spelling")
    expect(dialog.get_by_role("button", name="Save changes", exact=True)).to_have_count(0)
    assert lab.revisions.count() == 1

    content = dialog.locator("#vr-form-content")
    expect(content).to_have_attribute("aria-busy", "false")
    dialog.get_by_role("link", name="Reload this form").press("Enter")
    confirmation = page.get_by_role("dialog", name="Discard unsaved changes?")
    expect(confirmation.get_by_role("button", name="Keep editing", exact=True)).to_be_focused()
    discard = confirmation.get_by_role("button", name="Discard changes", exact=True)
    page.keyboard.press("Shift+Tab")
    expect(discard).to_be_focused()
    page.keyboard.press("Enter")
    expect(confirmation).to_be_hidden()
    expect(dialog.get_by_text("Location needs review", exact=True)).to_be_visible()
    expect(content).to_have_attribute("aria-busy", "false")
    expect(dialog.get_by_text("E2E-FEN · Example Updated Fen Harbour · revision 2")).to_be_visible()
    expect(field(dialog, "Name")).to_have_value(NAME)
    expect(field(dialog, "Name")).to_be_focused()
    field(dialog, "Reason for change").fill("Reviewed the changed outside location.")
    save(dialog)
    expect(dialog).to_be_hidden()
    history = page.get_by_role("region", name="Revision history")
    expect(history.get_by_text("Reviewed the changed outside location.")).to_be_visible()
    expect(
        history.get_by_text("E2E-FEN · Example Fen Harbour · location revision 1")
    ).to_be_visible()
    expect(
        history.get_by_text("E2E-FEN · Example Updated Fen Harbour · location revision 2")
    ).to_be_visible()

    inactive = set_location(actor, renamed, is_active=False)
    page.reload()
    dialog = open_form(page, "Retire referral laboratory")
    expect(field(dialog, "Name")).to_have_count(0)
    field(dialog, "Reason for change").fill("Retired while the linked place is unavailable.")
    save(dialog, "Retire referral laboratory")
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-page-meta").get_by_text("Retired", exact=True)).to_be_visible()
    assert not Laboratory.objects.get(pk=lab.pk).is_active

    restored = set_location(actor, inactive, is_active=True)
    page.reload()
    dialog = open_form(page, "Review location")
    field(dialog, "Active").check()
    field(dialog, "Reason for change").fill("Reviewed the restored outside location.")
    save(dialog)
    expect(dialog).to_be_hidden()
    expect(history.get_by_text("Reviewed the restored outside location.")).to_be_visible()
    lab.refresh_from_db()
    assert lab.is_active and lab.location_revision.revision == restored.revision

    page.goto(LIST)
    scope = page
    if view.phone:
        page.get_by_role("button", name=re.compile("^Filter and sort")).click()
        scope = page.get_by_role("dialog", name="Filter and sort")
    field(scope, "Search").fill("E2E-HARBOUR")
    scope.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page.get_by_role("rowheader", name=NAME)).to_be_visible()
    page.get_by_role("rowheader", name=NAME).get_by_role("link").press("Enter")
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Referral laboratories"
    ).press("Enter")
    expect(page).to_have_url(re.compile(r"q=E2E-HARBOUR"))
    check_layout(page, view, "referral laboratory filtered list")
    assert page.console_errors == []


def test_staff_can_read_and_supervisor_can_submit_with_scripts_disabled(
    page, browser, browser_context_args, demo, outside
):
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        native = context.new_page()
        sign_in(native, "demo_supervisor", demo.password)
        native.goto(LIST)
        native.get_by_role("link", name=CREATE, exact=True).first.click()
        expect(native.get_by_role("heading", name=CREATE, level=1)).to_be_visible()
        field(native, "Name").fill(NAME)
        field(native, "Code").fill("E2E-NOSCRIPT")
        field(native, "Address").fill(ADDRESS)
        field(native, "Outside location").select_option(value=str(outside.revisions.get().pk))
        native.get_by_role("button", name="Create referral laboratory", exact=True).click()
        expect(native.get_by_role("heading", name=NAME, level=1)).to_be_visible()
        location = native.url

        context.clear_cookies()
        sign_in(native, "demo_billing", demo.password)
        native.goto(location)
        expect(native.get_by_role("heading", name=NAME, level=1)).to_be_visible()
        expect(native.get_by_role("region", name="Revision history")).to_be_visible()
        expect(native.get_by_role("link", name=EDIT, exact=True)).to_have_count(0)
        native.goto(LIST)
        expect(native.get_by_role("link", name=CREATE, exact=True)).to_have_count(0)
    finally:
        context.close()

    lab = Laboratory.objects.get(code="E2E-NOSCRIPT")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(location)
    dialog = open_form(page, EDIT)
    expect(field(dialog, "Address")).to_have_value(ADDRESS)
    reason = "Only the submission transport changed."
    field(dialog, "Reason for change").fill(reason)
    save(dialog)
    expect(dialog.get_by_text("Change at least one detail before saving.")).to_be_visible()
    expect(field(dialog, "Reason for change")).to_have_value(reason)
    lab.refresh_from_db()
    assert lab.address == lab.revisions.get().address == ADDRESS
    assert lab.revision == 1
    assert (
        AuditEvent.objects.filter(object_type="referrals.laboratory", object_id=str(lab.pk)).count()
        == 1
    )
