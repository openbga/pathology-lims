"""A demo client finds, follows and downloads exact versions of signed addenda."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_portal_home import count, queue
from test_portal_reports import check_help, check_layout, download

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.confirmation
def test_demo_client_finds_addenda_after_opening_and_follows_their_targets(
    page: Page, demo, view: View, mailoutbox
):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from clients.portal_cases import ADDENDUM_OR_AMENDED
    from core.models import AccessRecord
    from jobs.models import Notice, NoticeStatus, NotSentReason
    from jobs.registry import REPORT_READY
    from reports.models import ReportVersion
    from reports.tests.addenda import addendum
    from reports.tests.conftest import sign

    sign_in(page, "demo_client", demo.password)
    reports = queue(page, "new-reports")
    additions = queue(page, "addenda-and-amended-reports")
    assert count(additions) == count(reports) == 0
    additions.press("Enter")
    expect(page.get_by_text("No reports match these filters", exact=True)).to_be_visible()
    check_help(page, "portal-cases")
    nav = page.get_by_role("navigation", name="Portal")
    home = nav.get_by_role("link", name="Home", exact=True)

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    original = sign(signer, case, password=demo.password)
    message = "Synthetic interpretation added after the original."
    first = addendum(signer, case, original, password=demo.password, text=message)
    second = addendum(signer, case, first, password=demo.password)
    sibling = addendum(signer, case, original, password=demo.password)
    for version in (original, first, second, sibling):
        notices = Notice.objects.filter(
            topic=REPORT_READY,
            object_id=version.pk,
            reference=case.number,
            status=NoticeStatus.NOT_SENT,
            not_sent_reason=NotSentReason.MAIL_OFF,
        )
        assert notices.filter(recipient__username="demo_client").exists()
    assert not mailoutbox

    home.press("Enter")
    assert count(additions) == 3 and count(reports) == 4
    expect(additions).to_contain_text("3 demonstration records")
    expect(additions).to_contain_text("Oldest signed")
    expect(page.get_by_role("main")).not_to_contain_text(case.patient.family_name)
    check_layout(page, view, "Home with addenda")
    open_help(page)
    assert help_id(page) == "portal-home"
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("Addenda and amended reports")
    help_panel.get_by_role("button", name="Close documentation").click()

    assert_focus_ring(additions)
    if view.phone:
        assert additions.bounding_box()["height"] >= 44
    additions.press("Enter")
    url = reverse("portal:cases", query={"queue": ADDENDUM_OR_AMENDED})
    expect(page).to_have_url(re.compile(re.escape(url) + "$"))
    table = page.get_by_role("table", name="Addendum or amended", exact=True)
    rows = table.locator("tbody tr")
    expect(rows).to_have_count(3)
    expect(table).not_to_contain_text(original.number)
    expect(table).not_to_contain_text(message)
    check_layout(page, view, "Addendum or amended")
    check_help(page, "portal-cases")
    opened = AccessRecord.objects.filter(
        account__username="demo_client", capacity="client", object_type="reports.reportversion"
    )
    assert not opened.exists()
    first_row = rows.filter(has_text=first.number)
    download(page, first_row, ReportVersion.objects.get(pk=first.pk))
    assert opened.get(kind="file").object_id == str(first.pk)
    home.press("Enter")
    assert count(additions) == count(reports) == 3
    additions.press("Enter")
    first_row.get_by_role("link", name=case.number, exact=True).press("Enter")

    versions = page.get_by_role("table", name="Signed reports", exact=True)
    newest, latter, earlier, initial = (
        versions.locator(f'[id="report-{version.number}"]')
        for version in (sibling, second, first, original)
    )
    expect(newest).to_contain_text("Latest")
    expect(newest).not_to_contain_text("Current for its findings")
    for row in (latter, earlier, initial):
        expect(row).to_contain_text("Current for its findings")
        expect(row).not_to_contain_text("Latest")
    expect(versions.get_by_role("columnheader", name="Supplemented by")).to_have_count(1)
    expect(versions).not_to_contain_text(message)
    jump = latter.get_by_role("link", name=first.number, exact=True)
    assert_focus_ring(jump)
    if view.phone:
        assert jump.bounding_box()["height"] >= 44
    jump.press("Enter")
    expect(page).to_have_url(re.compile(f"#report-{first.number}$"))
    expect(earlier).to_be_focused()
    earlier.get_by_role("link", name=second.number, exact=True).press("Enter")
    expect(latter).to_be_focused()
    skipped = initial.get_by_role("link", name="2 addenda", exact=True)
    assert_focus_ring(skipped)
    if view.phone:
        assert skipped.bounding_box()["height"] >= 44
    skipped.press("Enter")
    links = page.locator(f'[id="addenda-for-{original.number}"]')
    expect(links).to_be_focused()
    expect(links.get_by_role("link")).to_have_count(2)
    jump_to_sibling = links.get_by_role("link", name=sibling.number, exact=True)
    if view.phone:
        assert jump_to_sibling.bounding_box()["height"] >= 44
    jump_to_sibling.press("Enter")
    expect(newest).to_be_focused()
    check_layout(page, view, "Signed report relationships")
    check_help(page, "portal-case")
    assert set(opened.filter(kind="record").values_list("object_id", flat=True)) == {
        str(version.pk) for version in (original, first, second, sibling)
    }
    for row, version in ((newest, sibling), (latter, second), (initial, original)):
        download(page, row, ReportVersion.objects.get(pk=version.pk))
    assert set(opened.filter(kind="file").values_list("object_id", flat=True)) == {
        str(version.pk) for version in (original, first, second, sibling)
    }
    home.press("Enter")
    assert count(reports) == 0 and count(additions) == 3
    assert page.console_errors == []

    switch_to(page, "demo_client_site", demo.password)
    assert count(additions) == 0
    assert page.goto(reverse("portal:case", args=[case.pk])).status == 404
    assert page.goto(reverse("portal:download", args=[second.number])).status == 404
