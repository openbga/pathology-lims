"""A demo client can find amendments and open the exact signed versions."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import switch_to
from test_keyboard_focus import assert_focus_ring
from test_portal_home import count, queue
from test_portal_reports import check_help, check_layout, download

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.confirmation
def test_demo_client_follows_replacements_and_downloads_earlier_reports(
    page: Page, demo, view: View, mailoutbox
):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from clients.portal_cases import ADDENDUM_OR_AMENDED
    from core.models import AccessRecord
    from jobs.models import Notice, NoticeStatus, NotSentReason
    from jobs.registry import REPORT_READY
    from reports.models import ReportFile, ReportVersion
    from reports.tests.addenda import addendum
    from reports.tests.amendments import amendment
    from reports.tests.conftest import sign

    sign_in(page, "demo_client", demo.password)
    reports = queue(page, "new-reports")
    additions = queue(page, "addenda-and-amended-reports")
    assert count(additions) == count(reports) == 0
    additions.press("Enter")
    expect(page.get_by_text("No reports match these filters", exact=True)).to_be_visible()
    failed_queue = reverse("portal:cases", query={"queue": "unknown"})
    assert page.goto(failed_queue).status == 200
    expect(page.get_by_text("These filters cannot be applied", exact=True)).to_be_visible()
    if view.phone:
        sheet = page.get_by_role("dialog", name="Filter and sort", exact=True)
        expect(sheet.get_by_role("combobox", name="Queue")).to_be_focused()
        page.keyboard.press("Escape")
        expect(sheet).to_be_hidden()
        expect(page.get_by_role("button", name="Filter and sort", exact=True)).to_be_focused()
    clear = page.get_by_role("link", name="Clear filters", exact=True)
    assert_focus_ring(clear)
    clear.press("Enter")
    expect(page.get_by_role("table", name="Cases", exact=True)).to_be_visible()

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    assert not ReportVersion.objects.filter(report__case=case).exists()
    original = sign(signer, case, password=demo.password)
    earlier_pdf = bytes(ReportFile.objects.with_pdf().get(version_id=original.pk).pdf)
    older_text = "Synthetic supplemental finding."
    older = addendum(signer, case, original, text=older_text, password=demo.password)
    reason = "Synthetic correction to the anatomical site."
    corrected = amendment(
        signer,
        case,
        original,
        reason=reason,
        values=(("site:A", "Skin, mid back"),),
        password=demo.password,
    )
    latest = addendum(signer, case, older, password=demo.password)
    versions = {
        item.pk: ReportVersion.objects.get(pk=item.pk)
        for item in (original, older, corrected, latest)
    }
    for item in versions.values():
        assert Notice.objects.filter(
            topic=REPORT_READY,
            object_id=item.pk,
            reference=case.number,
            status=NoticeStatus.NOT_SENT,
            not_sent_reason=NotSentReason.MAIL_OFF,
            recipient__username="demo_client",
        ).exists()
    assert not mailoutbox

    nav = page.get_by_role("navigation", name="Portal")
    home = nav.get_by_role("link", name="Home", exact=True)
    home.press("Enter")
    assert count(additions) == 3 and count(reports) == 4
    expect(additions).to_contain_text("3 demonstration records")
    check_layout(page, view, "Portal Home with amendments")
    assert_focus_ring(additions)
    if view.phone:
        assert additions.bounding_box()["height"] >= 44
    additions.press("Enter")
    queue_url = reverse("portal:cases", query={"queue": ADDENDUM_OR_AMENDED})
    expect(page).to_have_url(re.compile(re.escape(queue_url) + "$"))
    recent = page.get_by_role("table", name="Addendum or amended", exact=True)
    expect(recent.locator("tbody tr")).to_have_count(3)
    amended_row = recent.locator("tbody tr").filter(has_text=corrected.number)
    expect(amended_row).to_contain_text("Amended report")
    expect(recent).not_to_contain_text(original.number)
    expect(recent).not_to_contain_text(reason)
    check_layout(page, view, "Amendments queue")
    check_help(page, "portal-cases")

    opened = AccessRecord.objects.filter(
        account__username="demo_client", capacity="client", object_type="reports.reportversion"
    )
    assert not opened.exists()
    amended_row.get_by_role("link", name=case.number, exact=True).press("Enter")
    table = page.get_by_role("table", name="Signed reports", exact=True)
    expect(table.locator("caption")).to_contain_text("versions available to your account")
    first, previous, current, newest = (
        table.locator(f'[id="report-{item.number}"]')
        for item in (original, older, corrected, latest)
    )
    expect(first).to_contain_text("Replaced")
    expect(first).not_to_contain_text("Current for its findings")
    expect(previous).to_contain_text("Added findings still apply")
    expect(previous).to_contain_text("Earlier shared context")
    expect(current).to_contain_text("Current shared findings")
    expect(current).not_to_contain_text("Latest")
    expect(newest).to_contain_text("Latest")
    expect(table).not_to_contain_text(older_text)
    expect(table).not_to_contain_text(reason)
    check_layout(page, view, "Signed report replacement links")
    check_help(page, "portal-case")

    forward = first.get_by_role("link", name=corrected.number, exact=True)
    backward = current.get_by_role("link", name=original.number, exact=True)
    assert_focus_ring(forward)
    if view.phone:
        for target in (
            forward,
            backward,
            first.get_by_role("link", name=re.compile("Download PDF")),
        ):
            size = target.bounding_box()
            assert min(size["height"], size["width"]) >= 44
    forward.press("Enter")
    expect(current).to_be_focused()
    backward.press("Enter")
    expect(first).to_be_focused()
    for row, issued in ((first, original), (current, corrected)):
        download(page, row, versions[issued.pk])
    assert bytes(ReportFile.objects.with_pdf().get(version_id=original.pk).pdf) == earlier_pdf
    assert set(opened.filter(kind="record").values_list("object_id", flat=True)) == {
        str(pk) for pk in versions
    }
    assert set(opened.filter(kind="file").values_list("object_id", flat=True)) == {
        str(original.pk),
        str(corrected.pk),
    }
    home.press("Enter")
    assert count(reports) == 0 and count(additions) == 3
    assert page.console_errors == []

    switch_to(page, "demo_client_site", demo.password)
    assert count(additions) == 0
    assert page.goto(reverse("portal:case", args=[case.pk])).status == 404
    assert page.goto(reverse("portal:download", args=[corrected.number])).status == 404
