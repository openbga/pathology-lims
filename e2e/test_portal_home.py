"""A seeded report moves from in progress to the ordering account's New reports queue."""

import re

import pytest
from conftest import View
from helpers import field, grid_search, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import open_review, switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_phone_layout import open_filter_sheet
from test_portal_reports import check_layout, download
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def queue(page: Page, key: str):
    return page.get_by_role("region", name="Work", exact=True).locator(f'[data-figure="{key}"]')


def count(link):
    return int(link.locator(".vr-queue-count").inner_text().split()[0])


def check_report_notices(page, view):
    from clients.models import ReportNoticePreference

    panel = page.get_by_role("region", name="Report notices", exact=True)
    expect(panel).to_contain_text("The laboratory has email turned off")
    for action, state in (("Turn off notices", "off"), ("Turn on notices", "on")):
        button = panel.get_by_role("button", name=action, exact=True)
        assert_focus_ring(button)
        if view.phone:
            assert button.bounding_box()["height"] >= 44
        with page.expect_request("**/portal/report-notices/") as change:
            button.press("Enter")
        assert change.value.method == "POST"
        expect(panel).to_contain_text(f"Report notices are {state} for your account.")
        expect(page.get_by_role("main")).to_contain_text(f"Report notices are now {state}")
        assert ReportNoticePreference.objects.get(user__username="demo_client").enabled == (
            state == "on"
        )
        check_layout(page, view, "Report notices")


@pytest.mark.confirmation
def test_demo_work_queues_and_unopened_report(page: Page, demo, view: View, mailoutbox):
    from django.urls import reverse

    from cases.seed import demo_cases
    from core.models import AccessRecord
    from jobs.models import Notice, NoticeStatus, NotSentReason
    from jobs.registry import REPORT_READY
    from reports.models import ReportVersion

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    patient = case.patient.family_name
    assert case.client.account_number == "EXDERM"

    sign_in(page, "demo_client", demo.password)
    check_report_notices(page, view)
    reports = queue(page, "new-reports")
    progress = queue(page, "cases-in-progress")
    assert count(reports) == 0
    starting = count(progress)
    assert starting > 0
    expect(page.get_by_role("main")).not_to_contain_text(patient)
    expect(page.get_by_text("Calculated", exact=False).first).to_be_visible()
    assert_focus_ring(progress)
    if view.phone:
        assert progress.bounding_box()["height"] >= 44
    check_layout(page, view, "Portal Home")
    definitions = page.get_by_role("button", name="Queue definitions", exact=True)
    assert_focus_ring(definitions)
    definitions.press("Enter")
    sheet = page.get_by_role("dialog", name="Queue definitions", exact=True)
    expect(sheet).to_be_visible()
    expect(sheet).to_contain_text("One row per version signed today")
    expect(sheet).to_contain_text("The oldest case is measured from receipt")
    check_layout(page, view, "Queue definitions")
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(definitions).to_be_focused()
    open_help(page)
    assert help_id(page) == "portal-home"
    documentation = page.locator("#vr-documentation")
    expect(documentation).to_contain_text("New reports")
    expect(documentation).to_contain_text("Cases in progress")
    expect(documentation).to_contain_text("Queue definitions")
    expect(documentation).to_contain_text("Turn off notices")
    documentation.get_by_role("button", name="Close documentation").click()
    expect(documentation).to_be_hidden()
    progress.press("Enter")
    expect(page).to_have_url(re.compile(r"/portal/cases/\?queue=in-progress$"))
    cases_table = page.get_by_role("table", name="Cases")
    expect(cases_table.get_by_text(reference)).to_be_visible()
    expect(cases_table.locator("tbody tr")).to_have_count(starting)
    check_layout(page, view, "Cases in progress")

    switch_to(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    version_number = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1, name=version_number)).to_be_visible()
    version = ReportVersion.objects.get(number=version_number)
    queued = Notice.objects.filter(topic=REPORT_READY, object_id=version.pk)
    assert queued.count() == 2
    assert (
        queued.filter(
            status=NoticeStatus.NOT_SENT,
            not_sent_reason=NotSentReason.MAIL_OFF,
            attempts=0,
            reference=case.number,
        ).count()
        == 2
    )
    assert queued.filter(recipient__username="demo_client").exists()
    assert queued.filter(
        contact__client=case.client, contact__responsibilities__contains=["results"]
    ).exists()
    assert not mailoutbox

    switch_to(page, "demo_client", demo.password)
    assert count(reports) == 1
    assert count(progress) == starting - 1
    expect(reports).to_contain_text("1 demonstration record")
    expect(reports).to_contain_text("Oldest signed")
    expect(page.get_by_role("main")).not_to_contain_text(patient)
    check_layout(page, view, "Home with a new report")
    reports.press("Enter")
    expect(page).to_have_url(re.compile(r"/portal/cases/\?queue=not-opened$"))
    table = page.get_by_role("table", name="Reports not opened by me", exact=True)
    row = table.locator("tbody tr").filter(has_text=reference)
    expect(row).to_contain_text(patient)
    expect(row).to_contain_text(version.number)
    expect(row).to_contain_text("Demonstration")
    expect(table.locator("tbody tr")).to_have_count(1)
    check_layout(page, view, "Reports not opened by me")

    if view.phone:
        open_filter_sheet(page)
    search = grid_search(page, "Filter cases")
    search.fill(patient)
    with page.expect_request("**/portal/cases/") as filtered:
        search.press("Enter")
    assert filtered.value.method == "POST"
    expect(page).to_have_url(re.compile(r"/portal/cases/$"))
    expect(table).to_be_visible()
    expect(row).to_contain_text(version.number)
    if view.phone:
        open_filter_sheet(page)
    remove_queue = page.get_by_role("button", name=re.compile(r"^Remove filter Queue"))
    assert_focus_ring(remove_queue)
    if view.phone:
        assert remove_queue.bounding_box()["height"] >= 44
    with page.expect_request("**/portal/cases/") as changed:
        remove_queue.press("Enter")
    assert changed.value.method == "POST"
    expect(page.get_by_role("table", name="Cases", exact=True)).to_be_visible()
    if view.phone:
        open_filter_sheet(page)
    expect(search).to_have_value(patient)
    assert patient not in page.url
    expect(
        page.get_by_role("table", name="Cases", exact=True).get_by_text(reference)
    ).to_be_visible()

    opened = AccessRecord.objects.filter(
        account__username="demo_client",
        object_type="reports.reportversion",
        object_id=str(version.pk),
    )
    assert not opened.exists()
    if view.phone:
        page.get_by_role("button", name="Close Filter and sort").click()
    nav = page.get_by_role("navigation", name="Portal")
    nav.get_by_role("link", name="Home", exact=True).click()
    reports.press("Enter")
    download(page, row, version)
    assert opened.get().kind == "file"
    nav.get_by_role("link", name="Home", exact=True).click()
    assert count(reports) == 0
    reports.press("Enter")
    expect(page.get_by_text("No reports match these filters")).to_be_visible()
    assert page.console_errors == []

    switch_to(page, "demo_client_site", demo.password)
    assert count(reports) == 0
    reports.press("Enter")
    expect(page.get_by_role("main")).not_to_contain_text(case.number)
    assert page.goto(reverse("portal:case", args=[case.pk])).status == 404
