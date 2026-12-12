"""A site account sees an open portal copy, then the signed version, until withdrawal."""

import pytest
from conftest import View
from helpers import field, grid_search, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import open_review, switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_phone_layout import open_filter_sheet
from test_portal_home import count, queue
from test_portal_reports import check_layout, download
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def check_copy_help(page, entry, *phrases):
    open_help(page)
    assert help_id(page) == entry
    panel = page.locator("#vr-documentation")
    for phrase in phrases:
        expect(panel).to_contain_text(phrase)
    panel.get_by_role("button", name="Close documentation").click()
    expect(panel).to_be_hidden()


@pytest.mark.confirmation
def test_site_portal_copy_through_sign_out_and_withdrawal(page: Page, demo, view: View, mailoutbox):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from clients.models import ClinicianAffiliation
    from core.models import AccessRecord
    from jobs.models import Notice, NoticeStatus, NotSentReason
    from jobs.registry import REPORT_READY
    from reports.delivery import add_copy, withdraw_copy
    from reports.delivery_selectors import copy_review, withdrawal_review
    from reports.models import ReportVersion

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    actor = User.objects.get(username="demo_client_services")
    account = User.objects.get(username="demo_client_site")
    link = ClinicianAffiliation.objects.get(
        client=account.client, site__code="SURG", is_active=True
    )
    assert case.client_id != account.client_id
    sign_in(page, account.username, demo.password)
    progress = queue(page, "cases-in-progress")
    initial = count(progress)
    recipient = add_copy(
        actor=actor,
        case_id=case.pk,
        affiliation_id=link.pk,
        method="portal",
        seen=copy_review(actor, case.pk, link.pk, "portal").seen,
        confirm_portal=True,
    )
    page.reload()
    assert count(progress) == initial + 1
    main = page.get_by_role("main")
    expect(main).not_to_contain_text(case.patient.family_name)
    check_copy_help(page, "portal-home", "orders and portal copies")
    progress.press("Enter")
    table = page.get_by_role("table", name="Cases", exact=True)
    row = table.locator("tbody tr").filter(has_text=case.number)
    for text in ("Portal copy", "Demonstration", "In progress", "Not signed yet"):
        expect(row).to_contain_text(text)
    expect(row).not_to_contain_text(reference)
    check_layout(page, view, "Open portal copy")
    if view.phone:
        open_filter_sheet(page)
    search = grid_search(page, "Filter cases")
    search.fill(reference)
    with page.expect_request("**/portal/cases/") as search_request:
        search.press("Enter")
    assert search_request.value.method == "POST"
    expect(main).to_contain_text("No cases match this search")
    assert reference not in page.url and reference not in page.content()

    switch_to(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    number = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1, name=number)).to_be_visible()
    version = ReportVersion.objects.get(number=number)
    notice = Notice.objects.get(topic=REPORT_READY, object_id=version.pk, recipient=account)
    assert notice.report_client_id == account.client_id and notice.reference == case.number
    assert (
        notice.status == NoticeStatus.NOT_SENT and notice.not_sent_reason == NotSentReason.MAIL_OFF
    )
    assert notice.attempts == 0 and not mailoutbox

    switch_to(page, account.username, demo.password)
    reports = queue(page, "new-reports")
    assert count(progress) == initial and count(reports) == 1
    expect(reports).to_contain_text("1 demonstration record")
    assert_focus_ring(reports)
    reports.press("Enter")
    nav = page.get_by_role("navigation", name="Portal")
    cases = nav.get_by_role("link", name="Cases", exact=True)
    expect(cases).to_have_attribute("aria-current", "page")
    result = page.get_by_role("table", name="Reports not opened by me").locator("tbody tr")
    expect(result).to_have_count(1)
    for text in (number, "Portal copy", "Signed out", case.patient.family_name):
        expect(result).to_contain_text(text)
    for hidden in (reference, case.client.name, link.clinician.family_name):
        expect(main).not_to_contain_text(hidden)
    check_layout(page, view, "New portal copy")
    check_copy_help(page, "portal-cases", "Download PDF", "Portal copy", "Hidden references")
    opened = AccessRecord.objects.filter(
        account=account,
        capacity="client",
        object_type="reports.reportversion",
        object_id=str(version.pk),
    )
    assert not opened.exists()
    link_to_case = result.get_by_role("link", name=case.number, exact=True)
    assert_focus_ring(link_to_case)
    link_to_case.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(case.number)
    expect(main).to_contain_text("Portal copy")
    expect(main).not_to_contain_text("Your reference")
    expect(main).not_to_contain_text(reference)
    versions = page.get_by_role("table", name="Signed reports")
    expect(versions).to_contain_text(number)
    expect(versions).to_contain_text("Current")
    check_layout(page, view, "Signed portal copy")
    check_copy_help(page, "portal-case", "Download PDF", "Portal copy", "withdraw a portal copy")
    assert opened.get().kind == "record"
    download(page, versions, version)
    assert opened.filter(kind="file").count() == 1
    nav.get_by_role("link", name="Home", exact=True).click()
    assert count(reports) == 0
    reports.press("Enter")
    expect(main).to_contain_text("No reports match these filters")

    withdraw_copy(
        actor=actor,
        case_id=case.pk,
        recipient_id=recipient.pk,
        seen=withdrawal_review(actor, case.pk, recipient.pk).seen,
        reason="The synthetic office no longer needs a copy.",
    )
    cases.press("Enter")
    expect(table).to_be_visible()
    expect(main).not_to_contain_text(case.number)
    assert page.console_errors == []
    assert page.goto(reverse("portal:case", args=[case.pk])).status == 404
    assert page.goto(reverse("portal:download", args=[number])).status == 404
    assert opened.count() == 2 and not mailoutbox
