"""Correct a synthetic signed consultation with keyboard and native form controls."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_diagnosis import PASSWORD
from test_report_addenda import check_layout
from test_sign_out import drafted_case, header, signer

from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import calls
from reports.intraoperative_fields import RENEW
from reports.models import ReportVersion
from reports.tests.conftest import sign
from reports.tests.test_call_history import voiding

pytestmark = pytest.mark.django_db(transaction=True)

CATEGORY = "Other information relevant to care corrected (DEMO-CARE-DETAIL)"
PRELIMINARY = "Preliminary diagnosis (consultation 1, part A)"
COMMUNICATION = "Communication (consultation 1, part A)"
CORRELATION = "Correlation (consultation 1, part A)"
ORIGINAL = "Earlier synthetic wording."
REPLACEMENT = "Corrected synthetic wording.\nAdditional example line."
REASON = "Correct the wording recorded for the synthetic consultation."


def issued_case():
    author = signer("e2e_intraoperative_author")
    case = drafted_case("E2E-INTRAOPERATIVE-AMEND", author)
    correlation(author, result(author, receipt(author, case), preliminary=ORIGINAL))
    return author, case, sign(author, case, password=PASSWORD)


def test_recover_a_stale_consultation_choice_using_the_keyboard(page, demo, view):
    author, case, original = issued_case()
    candidate = conversation(author, case, message="Private synthetic call text.")
    sign_in(page, author.username, PASSWORD)
    page.goto(reverse("reports:amend", args=[original.number]))
    main = page.get_by_role("main")
    actions = header(page)
    save = actions.get_by_role("button", name="Save changes")
    review = actions.get_by_role("button", name="Review amendment")
    confirm = actions.get_by_role("button", name="Sign amendment")
    pick(field(page, "Category"), label=CATEGORY)
    field(page, "Reason").fill(REASON)
    actions.get_by_role("button", name="Open amendment").press("Enter")
    group = main.get_by_role("group", name="Consultation 1", exact=True)
    wording = field(page, PRELIMINARY)
    call = field(page, COMMUNICATION)
    outcome = field(page, CORRELATION)
    expect(group).to_be_visible()
    expect(main).not_to_contain_text(ORIGINAL)
    expect(wording).to_have_value("")
    expect(native_select(call)).to_have_value("")
    expect(native_select(outcome)).to_have_value("")
    check_layout(page, view, "Consultation amendment", primary=save)

    wording.fill(REPLACEMENT)
    pick(call, str(candidate.sequence))
    save.press("Enter")
    expect(outcome).to_be_focused()
    expect(main.get_by_text(RENEW, exact=True).first).to_be_visible()
    expect(wording).to_have_value(REPLACEMENT)
    expect(native_select(call)).to_have_value(str(candidate.sequence))
    expect(confirm).to_have_count(0)
    pick(outcome, label="Major discrepancy")
    save.press("Enter")
    review.press("Enter")
    proposed = main.get_by_role("region", name="Review amendment")
    expect(proposed).to_contain_text(f"Communication {candidate.sequence} · ")
    expect(proposed).to_contain_text("Major discrepancy")
    expect(proposed).not_to_contain_text(candidate.message)
    check_layout(page, view, "Review consultation amendment", primary=confirm)

    calls.void_call(**voiding(author, candidate))
    field(page, "Your password").fill(PASSWORD)
    confirm.press("Enter")
    expect(main).to_contain_text("Consultation choices changed")
    expect(main).to_contain_text("No replacement communications are available")
    expect(wording).to_have_value(REPLACEMENT)
    expect(native_select(outcome)).to_have_value("major")
    expect(review).to_have_count(0)
    assert ReportVersion.objects.filter(report__case=case).count() == 1
    pick(call, label="Leave unchanged")
    save.press("Enter")
    review.press("Enter")
    expect(proposed).not_to_contain_text(COMMUNICATION)
    expect(proposed).to_contain_text("Major discrepancy")
    field(page, "Your password").fill(PASSWORD)
    confirm.press("Enter")
    signed = ReportVersion.objects.get(replaces_id=original.pk)
    expect(main.get_by_role("region", name="Intraoperative consultations")).to_contain_text(
        "Major discrepancy"
    )
    expect(page.get_by_role("heading", level=1, name=signed.number)).to_be_visible()
    assert not page.console_errors


def test_native_consultation_form_supports_review_and_signature(
    browser, browser_context_args, demo
):
    author, _, original = issued_case()
    context = browser.new_context(
        **(
            browser_context_args
            | {"java_script_enabled": False, "viewport": {"width": 360, "height": 800}}
        )
    )
    try:
        page = context.new_page()
        sign_in(page, author.username, PASSWORD)
        page.goto(reverse("reports:amend", args=[original.number]))
        actions = header(page)
        field(page, "Category").select_option(label=CATEGORY)
        field(page, "Reason").fill(REASON)
        actions.get_by_role("button", name="Open amendment").press("Enter")
        expect(field(page, COMMUNICATION)).to_be_visible()
        expect(field(page, COMMUNICATION).locator("option")).to_have_count(1)
        wording = field(page, PRELIMINARY)
        wording.fill(REPLACEMENT)
        save = actions.get_by_role("button", name="Save changes")
        save.press("Enter")
        expect(field(page, CORRELATION)).to_have_attribute("aria-invalid", "true")
        expect(wording).to_have_value(REPLACEMENT)
        field(page, CORRELATION).select_option(label="Agreement")
        save.press("Enter")
        actions.get_by_role("button", name="Review amendment").press("Enter")
        expect(page.get_by_role("region", name="Review amendment")).to_contain_text("Agreement")
        field(page, "Your password").fill(PASSWORD)
        actions.get_by_role("button", name="Sign amendment").press("Enter")
        signed = ReportVersion.objects.get(replaces_id=original.pk)
        expect(page.get_by_role("heading", level=1, name=signed.number)).to_be_visible()
    finally:
        context.close()
