"""Review, sign, supplement and correct the call log on a synthetic case."""

import json

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import open_review
from test_documentation import help_id, open_help
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)

WORDING = "Demonstration conversation about part A."
CORRECTED = "Corrected demonstration conversation about part A."
WARNING = "Authorized report recipients will see the printed names and what was communicated."


def check_review(page, view, title, placement, message, primary):
    main = page.get_by_role("main")
    log = main.get_by_role("region", name="Call log", exact=True)
    expect(log).to_have_count(1)
    expect(log).to_contain_text(message)
    expect(log).to_contain_text("Demonstration Liaison")
    expect(log).to_contain_text("Phone")
    expect(main.get_by_text(placement, exact=True)).to_be_visible()
    expect(main.get_by_text(WARNING)).to_be_visible()
    for value in main.locator("input[type=hidden]").evaluate_all(
        "(fields) => fields.map(f => f.value)"
    ):
        assert message not in value
    assert message not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    check_layout(
        page,
        view,
        title,
        primary=primary,
        links=(main.get_by_role("link", name="Call log", exact=True),),
    )


def check_help(page, entry):
    open_help(page)
    assert help_id(page) == f"reports-{entry}"
    expect(page.locator("#vr-documentation")).to_contain_text("Call log")
    page.get_by_role("button", name="Close documentation").press("Enter")


def forget_review(page, title, message, event):
    page.evaluate(
        "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted: true}))", event
    )
    main = page.get_by_role("main")
    expect(main).to_contain_text(f"{title} hidden after leaving the page.")
    expect(main.locator("input, textarea, form, button, a")).to_have_count(0)
    assert message not in page.content()


def test_sign_add_and_correct_the_printed_call_log(page: Page, demo, view: View):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from core.lab_profile import save_call_log_placement
    from core.models import AccessRecord, CallLogPlacement
    from reports import calls
    from reports.models import ReportFile, ReportVersion
    from reports.tests.test_amendment_contacts import person
    from reports.tests.test_call_history import recording

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    author = User.objects.get(username="demo_pathologist")
    admin = User.objects.get(username="demo_admin")
    recipient = person(case.client, "Demonstration Liaison", site=case.site)

    def placement(value):
        save_call_log_placement(
            actor=admin, placement=value, reason="Set placement for the demonstration report."
        )

    placement(CallLogPlacement.AFTER_DIAGNOSES)
    entry = calls.record_call(**recording(author, case, recipient, message=WORDING))
    main = page.get_by_role("main")
    password = field(page, "Your password")
    actions = header(page)
    sign_in(page, author.username, demo.password)
    open_review(page, case)
    actions.get_by_role("link", name="Sign out", exact=True).press("Enter")
    sign_url = page.url
    check_review(page, view, "Original review", "After diagnoses", WORDING, None)
    check_help(page, "sign")
    main.get_by_role("link", name="Call log", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name="Call log")).to_be_visible()
    count = AccessRecord.objects.filter(account=author, object_id=str(case.pk)).count()
    page.go_back()
    if AccessRecord.objects.filter(account=author, object_id=str(case.pk)).count() == count:
        expect(main).to_contain_text("Sign-out review hidden after leaving the page.")
        assert WORDING not in page.content()
    else:
        expect(main).to_contain_text(WORDING)
    page.goto(sign_url)
    forget_review(page, "Sign-out review", WORDING, "pagehide")
    page.goto(sign_url)

    placement(CallLogPlacement.BEFORE_SIGNATURE)
    password.fill(demo.password)
    sign_button(page).press("Enter")
    assert ReportVersion.objects.filter(report__case=case).count() == 0
    check_review(page, view, "Fresh original review", "Before signature", WORDING, None)
    expect(password).to_have_value("")
    password.fill(demo.password)
    sign_button(page).press("Enter")
    first = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1, name=first)).to_be_visible()
    original = ReportVersion.objects.get(number=first)
    original_pdf = ReportFile.objects.with_pdf().get(version=original).pdf

    actions.get_by_role("link", name="Add addendum").press("Enter")
    add_url = page.url
    review_add = actions.get_by_role("button", name="Review addendum")
    sign_add = actions.get_by_role("button", name="Sign addendum")
    text = field(page, "Addendum text")
    added_text = "Demonstration further work reviewed."
    text.fill(added_text)
    review_add.press("Enter")
    check_review(page, view, "Addendum review", "Before signature", WORDING, sign_add)
    check_help(page, "addendum")
    forget_review(page, "Addendum review", WORDING, "pageshow")
    page.goto(add_url)
    text.fill(added_text)
    review_add.press("Enter")
    password.fill(demo.password)
    sign_add.press("Enter")
    second = f"{case.number}-R2"
    expect(page.get_by_role("heading", level=1, name=second)).to_be_visible()

    calls.record_call(**recording(author, case, recipient, prior=entry, message=CORRECTED))
    actions.get_by_role("link", name="Amend report").press("Enter")
    amend_url = page.url
    pick(
        field(page, "Category"),
        label="Other information relevant to care corrected (DEMO-CARE-DETAIL)",
    )
    field(page, "Reason").fill("Demonstration correction to the printed conversation.")
    actions.get_by_role("button", name="Open amendment").press("Enter")
    correct = field(page, "Correct printed call log")
    expect(correct).not_to_be_checked()
    correct.press("Space")
    expect(correct).to_be_checked()
    actions.get_by_role("button", name="Save changes").press("Enter")
    expect(correct).to_be_checked()
    review_amend = actions.get_by_role("button", name="Review amendment")
    sign_amend = actions.get_by_role("button", name="Sign amendment")
    review_amend.press("Enter")
    expect(main.get_by_role("region", name="Review amendment")).to_contain_text("Printed call log")
    check_review(page, view, "Amendment review", "Before signature", CORRECTED, sign_amend)
    check_help(page, "amend")
    forget_review(page, "Amendment", CORRECTED, "pagehide")
    page.goto(amend_url)
    review_amend.press("Enter")
    password.fill(demo.password)
    sign_amend.press("Enter")
    third = f"{case.number}-R3"
    expect(page.get_by_role("heading", level=1, name=third)).to_be_visible()
    expect(main.get_by_role("region", name="Call log", exact=True)).to_contain_text(CORRECTED)
    check_help(page, "version")

    issued = list(ReportVersion.objects.filter(report__case=case).order_by("sequence"))
    for issue, message in zip(issued, (WORDING, WORDING, CORRECTED), strict=True):
        assert json.loads(issue.content)["call_log"]["entries"][0]["message"] == message
    assert issued[-1].replaces.number == second
    assert ReportFile.objects.with_pdf().get(version=original).pdf == original_pdf
    assert reverse("reports:call_log", args=[case.pk]) not in page.url
    assert page.console_errors == []
