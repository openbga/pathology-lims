"""Review and sign the prepared case, then correct the reported adequacy."""

import pytest
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import expect
from test_cytology_grossing import fresh_part
from test_diagnosis import open_review
from test_documentation import help_article, help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

from accounts.models import User
from catalog.selectors import default_stain
from core.models import AccessRecord
from cytology.tests.screen_helpers import details, direct, screen
from histology.tests.test_staining_services import done
from reports.models import ReportVersion
from reports.tests.test_cytology_release import diagnose

pytestmark = pytest.mark.django_db(transaction=True)

ASSESSMENT = "Example initial assessment."
CORRECTED = "Example corrected assessment.\nSecond line."
NOTE = "Staff observation on this preparation."
WHY = "Correct the printed assessment for part A."


def ready_case():
    part = fresh_part()
    case = part.case
    screener = User.objects.get(username="demo_cytotechnologist")
    details(screener, part, ASSESSMENT)
    slide = direct(screener, part, default_stain())
    done(User.objects.get(username="demo_histotechnologist"), case, slide)
    screen(screener, case, notes=NOTE)
    diagnose(
        case,
        User.objects.get(username="demo_pathologist"),
        User.objects.get(username="demo_supervisor"),
    )
    return case


def check_help(page, name, term, detail):
    open_help(page)
    assert help_id(page) == f"reports-{name}"
    drawer = help_article(page)
    expect(drawer.get_by_role("heading", level=2)).to_be_focused()
    drawer.get_by_role("searchbox", name="Find a field or action").fill(term)
    expect(drawer.get_by_text(detail)).to_be_visible()
    page.get_by_role("button", name="Close documentation").press("Enter")
    expect(page.locator("#vr-documentation")).not_to_be_visible()


def leave(page, event, message):
    page.evaluate(
        "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted: true}))", event
    )
    main = page.get_by_role("main")
    expect(main).to_contain_text(message)
    expect(main.locator("form, input, textarea, button, a")).to_have_count(0)
    state = page.evaluate("() => JSON.stringify([localStorage, sessionStorage])")
    for text in (ASSESSMENT, NOTE, CORRECTED.splitlines()[0], WHY):
        assert text not in page.content() and text not in state


def test_sign_and_correct_cytology_with_keyboard(page, demo, sign_in_as, view):
    case = ready_case()
    sign_in_as("pathologist")
    open_review(page, case)
    actions = header(page)
    actions.get_by_role("link", name="Sign out", exact=True).press("Enter")
    main = page.get_by_role("main")
    staff = main.get_by_role("region", name="Cytology screening")
    printed = main.get_by_role("region", name="Cytology preparations")
    expect(staff).to_contain_text(NOTE)
    expect(printed).not_to_contain_text(NOTE)
    expect(printed).to_contain_text(ASSESSMENT)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(main.locator("[data-vr-kept]")).to_have_count(0)
    submit = sign_button(page)
    password = field(page, "Your password")
    check_layout(page, view, "Cytology sign-out", primary=submit)
    check_help(page, "sign", "Screening notes", "The report does not copy the screener")
    reads = AccessRecord.objects.filter(
        object_type="cases.case", object_id=str(case.pk), kind="record"
    )
    for event in ("pagehide", "pageshow"):
        before = reads.count()
        password.fill("Unsubmitted example password")
        leave(page, event, "Sign-out review hidden after leaving the page.")
        page.reload()
        expect(staff).to_contain_text(NOTE)
        assert reads.count() == before + 1

    submit.press("Enter")
    expect(password).to_be_focused()
    expect(password).to_have_attribute("aria-invalid", "true")
    password.fill(demo.password)
    expect(submit).to_be_in_viewport()
    assert submit.evaluate(
        """button => { const box = button.getBoundingClientRect();
        const target = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
        return target === button; }"""
    )
    password.press("Tab")
    expect(main.get_by_role("link", name="Cancel", exact=True)).to_be_focused()
    page.keyboard.press("Tab")
    expect(submit).to_be_focused()
    page.keyboard.press("Enter")
    first = f"{case.number}-R1"
    expect(page.get_by_role("heading", level=1, name=first)).to_be_visible()
    expect(printed).to_contain_text("Original review")
    expect(printed).to_contain_text(first)
    expect(main).not_to_contain_text(NOTE)
    expect(staff).to_have_count(0)
    check_layout(page, view, "Original review")
    amend = actions.get_by_role("link", name="Amend report")
    assert_focus_ring(amend)
    amend.press("Enter")
    pick(
        field(page, "Category"),
        label="Other information relevant to care corrected (DEMO-CARE-DETAIL)",
    )
    field(page, "Reason").fill(WHY)
    actions.get_by_role("button", name="Open amendment").press("Enter")
    adequacy = field(page, "Adequacy (A)")
    save = actions.get_by_role("button", name="Save changes")
    expect(adequacy).to_have_value("")
    expect(adequacy).to_have_attribute("maxlength", "2000")
    expect(adequacy).to_have_attribute("autocomplete", "off")
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(main).not_to_contain_text(ASSESSMENT)
    expect(main).not_to_contain_text(NOTE)
    check_layout(page, view, "Cytology correction", primary=save)
    check_help(page, "amend", "Cytology adequacy", "You cannot clear it.")
    field(page, "Site (A)").press("Tab")
    expect(adequacy).to_be_focused()
    expect(adequacy).not_to_have_css("box-shadow", "none")
    adequacy.fill(CORRECTED)
    field(page, "Reason").fill("")
    save.press("Enter")
    expect(field(page, "Reason")).to_be_focused()
    expect(adequacy).to_have_value(CORRECTED)
    field(page, "Reason").fill(WHY)
    save.press("Enter")
    review = actions.get_by_role("button", name="Review amendment")
    expect(review).to_be_visible()
    expect(adequacy).to_have_value(CORRECTED)
    review.press("Enter")
    summary = main.get_by_role("region", name="Review amendment")
    expect(summary).to_contain_text("Adequacy (A)")
    expect(summary).to_contain_text(CORRECTED)
    expect(main).not_to_contain_text(NOTE)
    sign = actions.get_by_role("button", name="Sign amendment")
    check_layout(page, view, "Review corrected adequacy", primary=sign)
    leave(page, "pagehide", "Amendment hidden after leaving the page.")
    page.goto(reverse("reports:amend", args=[first]))
    expect(adequacy).to_have_value(CORRECTED)
    review.press("Enter")
    password.fill(demo.password)
    sign.press("Enter")
    second = f"{case.number}-R2"
    expect(page.get_by_role("heading", level=1, name=second)).to_be_visible()
    for text in (first, second, CORRECTED, "Corrected by", "Corrected at"):
        expect(printed).to_contain_text(text)
    expect(main).not_to_contain_text(NOTE)
    expect(printed).not_to_contain_text(ASSESSMENT)
    check_layout(page, view, "Signed adequacy correction")
    assert ReportVersion.objects.get(number=second).replaces.number == first
    actions.get_by_role("link", name="Add addendum").press("Enter")
    check_help(
        page, "addendum", "Cytology preparations", "Use Amend report to correct an assessment."
    )
    expect(main).not_to_contain_text(NOTE)
    assert page.console_errors == []
