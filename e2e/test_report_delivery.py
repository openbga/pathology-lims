"""Keyboard journey from copy selection through sign-out and manual report delivery."""

import re

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_case_corrections import demo_case
from test_diagnosis import editor, switch_to, thumb
from test_documentation import help_id
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import check_layout, download
from test_sign_out import drafted_case, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def _press(scope, name, role="link"):
    target = scope.get_by_role(role, name=name, exact=True)
    expect(target).to_be_enabled()
    target.press("Enter")


def _help(page, entry, label, *, dialog=False):
    scope = page.locator("#vr-form-dialog" if dialog else ".vr-topbar")
    trigger = scope.locator("[data-vr-documentation-toggle]")
    if dialog:
        # The title can appear before the form settles and places initial focus.
        expect(scope.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
        trigger.focus()
        expect(trigger).to_be_focused()
    trigger.press("Enter")
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    assert help_id(page) == entry
    expect(panel).to_contain_text(label)
    _press(panel, "Close documentation", "button")
    expect(panel).to_be_hidden()


def _pick(dialog, name, search, label):
    control = dialog.locator(".ts-wrapper").get_by_role("combobox", name=name)
    expect(control).to_be_visible()
    control.press("ArrowDown")
    search_field = dialog.locator(".dropdown-input:visible")
    search_field.fill(search)
    expect(dialog.get_by_role("option", name=re.compile(label))).to_be_visible()
    search_field.press("ArrowDown")
    search_field.press("Enter")
    expect(control).to_contain_text(label)


def _add(page, view, search, recipient, method):
    _press(page, "Add copy recipient")
    dialog = editor(page, "Add copy recipient")
    if method == "Portal":
        _help(page, "reports-copy-add", "Review recipient", dialog=True)
    _pick(dialog, "Clinician and destination", search, recipient)
    choice = dialog.get_by_role("combobox", name="Delivery method")
    choice.press_sequentially(method)
    expect(choice).to_contain_text(method)
    _press(dialog, "Review recipient", "button")
    expect(dialog.get_by_role("button", name="Add copy recipient", exact=True)).to_be_visible()
    expect(dialog).to_contain_text(recipient)
    check_layout(page, view, f"Review {method}")
    if method == "Portal":
        expect(dialog).to_contain_text("Share this case now")
        expect(dialog).to_contain_text("the signed report and future addenda and amendments")
        expect(dialog).to_contain_text("An amendment may include corrected patient identification.")
        expect(dialog.locator("#id_confirm_portal")).to_have_accessible_name(
            re.compile(
                r"^I confirm this organization may see the case, the signed report and later "
                r"addenda and amendments in the portal\."
            )
        )
        expect(dialog).to_contain_text("Outpatient surgery center")
        _press(dialog, "Add copy recipient", "button")
        confirm = dialog.locator("#id_confirm_portal")
        expect(confirm).to_have_attribute("aria-invalid", "true")
        expect(confirm).to_be_focused()
        confirm.press("Space")
    _press(dialog, "Add copy recipient", "button")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Copy recipient added.", exact=True)).to_be_visible()


def _row(page, name):
    return (
        page.get_by_role("region", name="Destinations", exact=True)
        .locator("tbody tr")
        .filter(has_text=name)
    )


def _record(page, view, name, endpoint, *, other=False):
    _press(_row(page, name), "Record delivery")
    dialog = editor(page, "Record delivery")
    if other:
        _help(page, "reports-delivery-record", "Sent at", dialog=True)
        _pick(dialog, "Sent by", "demo_supervisor", "demo_supervisor")
    field(dialog, "Sent at").fill(timezone.localtime().strftime("%Y-%m-%d %H:%M:%S"))
    page.keyboard.press("Tab")
    used = field(dialog, "Destination used")
    used.fill(endpoint)
    if other:
        expect(used).to_be_focused()
        used.press("Escape")
        keep = page.get_by_role("button", name="Keep editing", exact=True)
        expect(keep).to_be_focused()
        keep.press("Escape")
        expect(keep).to_be_hidden()
        expect(used).to_be_focused()
        expect(used).to_have_value(endpoint)
        _press(dialog, "Record delivery", "button")
        expect(dialog.locator("#id_confirm_endpoint")).to_have_attribute("aria-invalid", "true")
        expect(used).to_have_value(endpoint)
    check_layout(page, view, "Record delivery")
    dialog.locator("#id_confirm_endpoint").press("Space")
    _press(dialog, "Record delivery", "button")
    expect(dialog).to_be_hidden()
    expect(_row(page, name)).to_contain_text("Delivered")


def test_case_move_stops_the_open_chooser_and_the_portal_confirmation(page: Page, demo, view: View):
    from accounts.models import User
    from cases.tests.issued import move_case
    from patients.models import Patient
    from reports.models import CopyRecipient

    case = demo_case("DEMO-REQ-002")
    supervisor = User.objects.get(username="demo_supervisor")
    other = (
        Patient.objects.filter(is_demonstration=True, is_active=True)
        .exclude(pk=case.patient_id)
        .order_by("pk")
        .first()
    )
    sign_in(page, "demo_client_services", demo.password)
    detail = reverse("cases:detail", args=[case.pk])
    page.goto(detail)
    for button, target in (("Review recipient", other.pk), ("Add copy recipient", case.patient_id)):
        _press(page, "Copy recipients")
        _press(page, "Add copy recipient")
        dialog = editor(page, "Add copy recipient")
        _pick(dialog, "Clinician and destination", "Tanaka surgery", "Example-Tanaka")
        method = dialog.get_by_role("combobox", name="Delivery method")
        method.press_sequentially("Portal")
        expect(method).to_contain_text("Portal")
        if button == "Add copy recipient":
            _press(dialog, "Review recipient", "button")
            confirm = dialog.locator("#id_confirm_portal")
            expect(confirm).to_be_enabled()
            confirm.press("Space")
        move_case(
            actor=supervisor, case_id=case.pk, to_patient=target, reason="Synthetic correction."
        )
        _press(dialog, button, "button")
        expect(dialog).to_contain_text("Check the case again")
        expect(dialog).to_contain_text("moved to another patient")
        expect(dialog).not_to_contain_text(other.number)
        expect(
            dialog.locator("button[type=submit], input[name=case_seen], input[name=seen]")
        ).to_have_count(0)
        assert not CopyRecipient.objects.filter(case=case).exists()
        check_layout(page, view, "Changed case")
        _press(dialog, "Return to case")
        discard = page.get_by_role("dialog", name="Discard unsaved changes?")
        _press(discard, "Discard changes", "button")
        expect(page).to_have_url(re.compile(re.escape(detail) + "$"))
    assert page.console_errors == []


@pytest.mark.confirmation
def test_copy_review_delivery_history_and_portal_withdrawal(page: Page, demo, view: View):
    from accounts.models import User
    from reports.models import ManualDelivery, ReportVersion

    author = User.objects.get(username="demo_pathologist")
    case = drafted_case("E2E-REPORT-COPY", author)
    number = f"{case.number}-R1"
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    check_layout(page, view, "Case with copy recipients")
    _press(page, "Copy recipients")
    add = page.get_by_role("link", name="Add copy recipient", exact=True)
    expect(add).to_be_visible()
    if view.phone:
        thumb(add, view.viewport, "Add copy recipient")
    assert_focus_ring(add)
    _help(page, "reports-copies", "Current selections")
    check_layout(page, view, "Copy recipients")
    _add(page, view, "Tanaka surgery", "Example-Tanaka", "Portal")
    _add(page, view, "Example-Moreno", "Example-Moreno", "Print")
    _add(page, view, "Example-Hale", "Example-Hale", "Fax")
    check_layout(page, view, "Selected recipients")

    switch_to(page, "demo_pathologist", demo.password)
    page.goto(reverse("reports:sign", args=[case.pk]))
    copies = page.get_by_role("region", name="Copy recipients", exact=True)
    expect(copies).to_contain_text("Example-Tanaka")
    expect(copies).to_contain_text("Outpatient surgery center")
    expect(copies).to_contain_text("Whole organization")
    check_layout(page, view, "Sign out")
    field(page, "Your password").fill(demo.password)
    sign_button(page).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(number)
    expect(page.get_by_role("main")).not_to_contain_text("Example-Tanaka")
    version = ReportVersion.objects.get(number=number)

    switch_to(page, "demo_client_site", demo.password)
    portal_case = reverse("portal:case", args=[case.pk])
    page.goto(portal_case)
    expect(page.get_by_role("heading", level=1)).to_have_text(case.number)
    expect(page.get_by_role("main")).not_to_contain_text(case.submitter_reference)
    download(page, page.get_by_role("table", name="Signed reports"), version)

    switch_to(page, "demo_client_services", demo.password)
    page.goto(reverse("reports:version", args=[number]))
    _press(page, "Report delivery")
    expect(page.get_by_role("heading", level=1)).to_have_text("Report delivery")
    expect(page.get_by_role("main")).to_contain_text("2 remaining")
    check_layout(page, view, "Report delivery")
    _help(page, "reports-delivery", "Record delivery")
    _record(page, view, "Example-Moreno", "Example desk", other=True)
    expect(page.get_by_role("main")).to_contain_text("1 remaining")
    sent = ManualDelivery.objects.get(destination__version=version)
    assert sent.sender.username == "demo_supervisor"
    assert sent.recorded_by.username == "demo_client_services"
    _record(page, view, "Example-Hale", "Example fax line")
    expect(page.get_by_role("main")).to_contain_text("Manual delivery complete")
    _press(_row(page, "Example-Hale"), "Correct delivery")
    dialog = editor(page, "Correct delivery")
    field(dialog, "Destination used").fill("Example fax corrected")
    field(dialog, "Reason").fill("Corrected the synthetic fax entry.")
    dialog.locator("#id_confirm_endpoint").press("Space")
    _press(dialog, "Correct delivery", "button")
    expect(dialog).to_be_hidden()
    history = page.get_by_role("region", name="History", exact=True)
    expect(history).to_contain_text("Example fax corrected")
    expect(history).to_contain_text("Example fax line")
    _press(_row(page, "Example-Hale"), "Void delivery")
    dialog = editor(page, "Void delivery")
    _help(page, "reports-delivery-void", "Reopen this destination", dialog=True)
    field(dialog, "Reason").fill("Delivery needs verification.")
    _press(dialog, "Void delivery", "button")
    expect(dialog).to_be_hidden()
    expect(history).to_contain_text("Delivery voided")
    expect(_row(page, "Example-Hale")).to_contain_text("Awaiting delivery")
    check_layout(page, view, "Reopened delivery")

    _press(page, "Copy recipients")
    _press(page, "Withdraw copy recipient")
    dialog = editor(page, "Withdraw copy recipient")
    _help(page, "reports-copy-withdraw", "Withdraw portal access", dialog=True)
    expect(dialog).to_contain_text("every report version, including future addenda and amendments")
    check_layout(page, view, "Withdraw portal access")
    field(dialog, "Reason").fill("Synthetic referral ended.")
    _press(dialog, "Withdraw copy recipient", "button")
    expect(dialog).to_be_hidden()
    expect(history).to_contain_text("Synthetic referral ended.")
    check_layout(page, view, "Withdrawn copy")
    assert page.console_errors == []
    switch_to(page, "demo_client_site", demo.password)
    assert page.goto(portal_case).status == 404
    assert page.goto(reverse("portal:download", args=[number])).status == 404
