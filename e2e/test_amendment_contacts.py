"""Resume a personal amendment and follow the independent client notice queue."""

import re
from datetime import timedelta

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total
from test_diagnosis import switch_to
from test_keyboard_focus import assert_focus_ring
from test_panel_spacing import CHECK
from test_requisition_queues import check_help, check_layout

from accounts.models import User
from cases.days import laboratory_zone
from cases.seed import demo_cases
from reports.amendments import open_amendment
from reports.dashboard import CLIENT_NOTICE, MY_AMENDMENTS
from reports.models import AmendmentCategory, AmendmentContact, ReportVersion
from reports.seed import EXAMPLE
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from requisitions.selectors import available_contacts

pytestmark = pytest.mark.django_db(transaction=True)


def amended_demo(password):
    """Keep the seed unsigned. Issue and correct its two-copy case in this test only."""
    assert not ReportVersion.objects.exists()
    author = User.objects.get(username="demo_pathologist")
    case = demo_cases([EXAMPLE])[EXAMPLE]
    category = AmendmentCategory.objects.get(code="DEMO-CARE-DETAIL")
    original = sign(author, case, password=password)
    amended = amendment(author, case, original, category=category, password=password)
    open_amendment(
        actor=author,
        case_id=case.pk,
        target_id=amended.pk,
        category_id=category.pk,
        category_revision=category.revision,
        reason="Check another site on the demonstration report.",
    )
    return case, amended


def follow(page, view, figure, title, article, count=1):
    page.goto(reverse("dashboard"))
    link = page.locator(f'[data-figure="{figure.key}"]')
    assert figure_count(link) == count
    if count:
        expect(link).to_contain_text(f"Oldest {figure.oldest_word}")
        expect(link).to_contain_text("1 demonstration record")
    assert_focus_ring(link)
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    assert list_total(page) == count
    check_layout(page, view, title)
    check_help(page, article)


def check_tables(page):
    # Standard lists and record tables fit their panels at the two reference desktop widths.
    original = page.viewport_size
    widths = (1280, 1440) if original["width"] >= 992 else (original["width"],)
    for width in widths:
        page.set_viewport_size({**original, "width": width})
        assert page.locator(".vr-table-wrap").evaluate_all(
            "tables => tables.every(el => el.scrollWidth <= el.clientWidth + 1)"
        ), width
        assert page.evaluate(CHECK)["problems"] == []
    page.set_viewport_size(original)


def open_version(page, version):
    check_tables(page)
    link = page.get_by_role("rowheader").get_by_role("link", name=version.number, exact=True)
    assert_focus_ring(link)
    link.press("Enter")


def dialog_action(page, view, action, article, *, row=None):
    trigger = row if row is not None else page
    link = trigger.get_by_role("link", name=re.compile(f"^{action}"))
    assert_focus_ring(link)
    # Both the correction and void must be reachable with the pointer even on a single row.
    link.click(trial=True)
    link.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    check_layout(page, view, action)
    check_help(page, article, dialog)
    return dialog


def test_resume_record_correct_and_void(page: Page, view: View, request, monkeypatch):
    # Give the synthetic report a past issue time so both contact times are already valid,
    # even when the journey starts just after the minute changes. Noon avoids the DST fold.
    lab_now = timezone.localtime(timezone.now(), laboratory_zone())
    issued_at = lab_now.replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    with monkeypatch.context() as history:
        history.setattr("signout.diagnosis._database_clock", lambda: issued_at)
        history.setattr("reports.services._database_clock", lambda: issued_at)
        demo = request.getfixturevalue("demo")
        case, version = amended_demo(demo.password)
    whole_minute = issued_at + timedelta(minutes=1)
    with_seconds = whole_minute + timedelta(seconds=17)
    assert version.signed_at < whole_minute < with_seconds <= timezone.now()
    sign_in(page, "demo_pathologist", demo.password)
    follow(page, view, MY_AMENDMENTS, "Worklist", "reports-amendment-worklist")
    expect(page.get_by_role("link", name="Assigned cases", exact=True)).to_be_visible()
    open_version(page, version)
    expect(page).to_have_url(re.compile(re.escape(reverse("reports:amend", args=[version.number]))))
    expect(page.get_by_role("heading", level=1)).to_have_text("Amend report")
    expect(field(page, "Reason")).to_have_value("Check another site on the demonstration report.")

    switch_to(page, "demo_client_services", demo.password)
    follow(page, view, CLIENT_NOTICE, "Amended reports", "reports-amended-reports")
    expect(page).to_have_url(re.compile(r"/amended/\?contact=missing$"))
    open_version(page, version)
    expect(page.get_by_role("heading", level=1)).to_have_text("Amendment contacts")
    check_help(page, "reports-amendment-contacts")
    check_layout(page, view, "Amendment contacts")
    reader = User.objects.get(username="demo_client_services")
    recipient = available_contacts(reader, case.pk).first()
    action = "Record client contact"
    dialog = dialog_action(page, view, action, "reports-contact-record")
    pick(field(dialog, "Method"), label="Phone")
    contact_time = field(dialog, "Contact time")
    given = with_seconds.strftime("%Y-%m-%d %H:%M:%S")
    contact_time.fill(given)
    contact_time.press("Tab")
    submit = dialog.get_by_role("button", name=action, exact=True)
    submit.press("Enter")
    expect(field(dialog, "Client contact")).to_be_focused()
    expect(native_select(field(dialog, "Method"))).to_have_value("phone")
    expect(contact_time).to_have_value(given)
    pick(field(dialog, "Client contact"), value=str(recipient.pk))
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    row = page.get_by_role("table", name="Current contacts").locator("tbody tr")
    expect(row).to_contain_text(recipient.name)
    expect(row).to_contain_text("Phone")
    check_layout(page, view, "Current contacts")
    check_tables(page)
    recorded = AmendmentContact.objects.get()
    assert recorded.recorded_by == reader
    assert recorded.occurred_at == with_seconds

    follow(page, view, CLIENT_NOTICE, "Amended reports", "reports-amended-reports", 0)
    page.goto(reverse("reports:amended_reports"))
    open_version(page, version)
    action = "Correct client contact"
    dialog = dialog_action(page, view, action, "reports-contact-correct", row=row)
    pick(field(dialog, "Method"), label="In person")
    contact_time = field(dialog, "Contact time")
    corrected_time = whole_minute.strftime("%Y-%m-%d %H:%M:%S")
    contact_time.fill(corrected_time)
    contact_time.press("Tab")
    expect(contact_time).to_have_value(corrected_time)
    submit = dialog.get_by_role("button", name=action, exact=True)
    submit.press("Enter")
    reason = field(dialog, "Reason")
    expect(reason).to_be_focused()
    expect(native_select(field(dialog, "Method"))).to_have_value("in_person")
    # The rebound datetime-local control normalizes away zero seconds before the shared
    # widget displays its value. The next submit still saves the exact whole minute.
    expect(contact_time).to_have_value(whole_minute.strftime("%Y-%m-%d %H:%M"))
    reason.fill("Correct the method on the demonstration log.")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(row).to_contain_text("In person")
    assert AmendmentContact.objects.get(supersedes=recorded).occurred_at == whole_minute
    action = "Void client contact"
    dialog = dialog_action(page, view, action, "reports-contact-void", row=row)
    field(dialog, "Reason").fill("The conversation concerned a different issue.")
    dialog.get_by_role("button", name=action, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("No current contacts recorded")).to_be_visible()
    expect(page.get_by_text("The conversation concerned a different issue.")).to_be_visible()
    assert AmendmentContact.objects.count() == 3
    follow(page, view, CLIENT_NOTICE, "Amended reports", "reports-amended-reports")
    assert page.console_errors == []
