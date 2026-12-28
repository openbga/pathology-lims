"""Sign and correct one send-out summary with the real operator controls."""

import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_marker_setup import check_help
from test_report_addenda import check_layout
from test_sign_out import header

from accounts.models import User
from cases.seed import demo_cases
from referrals import dispatch, sources
from referrals.models import Laboratory
from referrals.seed import DEMO_LABORATORY_CODE
from referrals.tests.test_dispatch import sending
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake
from reports.models import AmendmentCategory, ReportVersion
from reports.tests.conftest import sign

pytestmark = pytest.mark.django_db(transaction=True)
LOCAL = "Synthetic local send-out wording."
REVISED = "Synthetic corrected local wording."
WITHDRAWN = "The outside laboratory's original was withdrawn from use."
CHECKBOX = "I reviewed this original and want to use it for the correction."


@pytest.fixture
def sent_summary(demo):
    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    pathologist = User.objects.get(username="demo_pathologist")
    intake_user = User.objects.get(username="demo_supervisor")
    sign(pathologist, case, password=demo.password)
    laboratory = Laboratory.objects.get(code=DEMO_LABORATORY_CODE).revisions.latest("revision")
    sent = dispatch.send(
        **sending(intake_user, case, laboratory, case.parts.first().blocks.first())
    )
    source = sources.upload(**intake(intake_user, sent))
    return case, sent, source, intake_user


def safe(page):
    assert NUMBER.strip() not in page.content() and NAME not in page.content()
    expect(page.locator("[data-vr-keep], [data-vr-kept]")).to_have_count(0)


def test_pathologist_issues_and_corrects_the_exact_send_out(page, demo, view, sent_summary):
    case, sent, source, intake_user = sent_summary
    _, added, corrected, withdrawn = (f"{case.number}-R{number}" for number in range(1, 5))
    history = reverse("referrals:source-history", args=[case.pk, sent.pk])
    actions = header(page)
    main = page.get_by_role("main")

    sign_in(page, "demo_pathologist", demo.password)
    page.goto(history)
    check_help(page, page, "referrals-source-history", "Prepare or correct a local summary")
    main.get_by_role("link", name="Add addendum", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(rf"/{case.number}-R1/addendum/\?referral={source.pk}$"))
    review = actions.get_by_role("button", name="Review addendum", exact=True)
    check_layout(page, view, "Send-out addendum entry", primary=review)
    check_help(page, page, "reports-addendum", "Summarize a send-out")
    summary = field(page, "Send-out summary")
    review.press("Enter")
    expect(summary).to_be_focused()
    expect(summary).to_have_attribute("aria-invalid", "true")
    expect(main.get_by_role("link", name=re.compile("Download original PDF"))).to_be_visible()
    expect(main.get_by_text("Further-work results", exact=True)).to_have_count(0)
    summary.fill(LOCAL)
    review.press("Enter")
    preview = main.get_by_role("region", name="Review addendum", exact=True)
    expect(preview).to_contain_text(LOCAL)
    expect(preview.get_by_role("link", name="Original 1", exact=True)).to_be_visible()
    password = field(page, "Your password")
    sign_addendum = actions.get_by_role("button", name="Sign addendum", exact=True)
    check_layout(page, view, "Send-out addendum review", primary=sign_addendum)
    password.fill("incorrect-for-this-journey")
    sign_addendum.press("Enter")
    expect(password).to_be_focused()
    expect(password).to_have_value("")
    expect(preview).to_contain_text(LOCAL)
    safe(page)
    password.fill(demo.password)
    sign_addendum.press("Enter")
    expect(page.get_by_role("heading", name=added, level=1)).to_be_visible()

    successor = sources.upload(**intake(intake_user, sent, SECOND))
    page.reload()
    safe(page)
    main.get_by_role("link", name="Amend send-out summary", exact=True).press("Enter")
    category = AmendmentCategory.objects.filter(is_active=True).first()
    pick(field(page, "Category"), label=f"{category.name} ({category.code})")
    field(page, "Reason").fill("The performing laboratory sent a replacement example.")
    actions.get_by_role("button", name="Open amendment").press("Enter")
    check_help(page, page, "reports-amend", "Correct a send-out summary")
    original = main.get_by_role("link", name="Original 2", exact=True)
    expect(original).to_have_attribute("href", f"{history}#original-{successor.pk}")
    approval = field(page, CHECKBOX)
    expect(approval).not_to_be_checked()
    summary.fill(REVISED)
    save = actions.get_by_role("button", name="Save changes", exact=True)
    save.press("Enter")
    expect(approval).to_be_focused()
    expect(summary).to_have_value(REVISED)
    approval.press("Space")
    save.press("Enter")
    expect(approval).to_be_checked()
    expect(summary).to_have_value(REVISED)
    review_amendment = actions.get_by_role("button", name="Review amendment", exact=True)
    check_layout(page, view, "Send-out correction editor", primary=review_amendment)
    review_amendment.press("Enter")
    corrected_summary = main.get_by_role("region", name="Review send-out correction")
    expect(corrected_summary).to_contain_text(REVISED)
    expect(corrected_summary.get_by_role("link", name="Original 2")).to_be_visible()
    sign_amend = actions.get_by_role("button", name="Sign amendment", exact=True)
    check_layout(page, view, "Send-out correction review", primary=sign_amend)
    safe(page)
    password.fill(demo.password)
    sign_amend.press("Enter")
    expect(page.get_by_role("heading", name=corrected, level=1)).to_be_visible()

    sources.withdraw(**action(intake_user, sent))
    page.reload()
    main.get_by_role("link", name="Amend send-out summary", exact=True).press("Enter")
    pick(field(page, "Category"), label=f"{category.name} ({category.code})")
    field(page, "Reason").fill("The latest original was withdrawn.")
    actions.get_by_role("button", name="Open amendment").press("Enter")
    expect(main.get_by_text("Original withdrawn", exact=True)).to_be_visible()
    expect(main.get_by_role("link", name=re.compile("Download original PDF"))).to_have_count(0)
    summary.fill(WITHDRAWN)
    approval.press("Space")
    save.press("Enter")
    review_amendment.press("Enter")
    expect(corrected_summary).to_contain_text(WITHDRAWN)
    safe(page)
    password.fill(demo.password)
    sign_amend.press("Enter")
    expect(page.get_by_role("heading", name=withdrawn, level=1)).to_be_visible()
    versions = ReportVersion.objects.filter(report__case=case)
    assert versions.get(number=added).referral_source_id == source.pk
    assert versions.get(number=withdrawn).amendment_revision.referral_withdrawal_id
    page.goto(reverse("cases:detail", args=[case.pk]))
    # The Retention panel lists each version as well.
    versions_panel = main.get_by_role("region", name="Report versions")
    row = versions_panel.get_by_role("row").filter(
        has=page.get_by_role("rowheader", name=withdrawn, exact=True)
    )
    expect(row).to_contain_text("Withdrawal explanation")
    expect(row).not_to_contain_text("Added findings still apply")
    assert page.console_errors == []
