"""Issue, supplement and correct the synthetic demonstration report on both screen sizes."""

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import open_review, switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import download
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)

REASON = "Demonstration correction to the printed site."
SITE = "Demonstration corrected site"
NEW_NAME = "Zzexample-Correction"


@pytest.mark.parametrize("event", ["pagehide", "pageshow"])
def test_leaving_an_identity_correction_or_signed_version_clears_the_whole_reading(
    page: Page, demo, event
):
    """Exercise each browser hook independently, even when the browser disables its cache."""
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from core.models import AccessKind, AccessRecord
    from reports.models import AmendmentCategory, ReportVersion
    from reports.tests.amendments import saved
    from reports.tests.conftest import sign

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    user = User.objects.get(username="demo_pathologist")
    original = sign(user, case, password=demo.password)
    category = AmendmentCategory.objects.get(code="DEMO-PATIENT-ID")
    amend = reverse("reports:amend", args=[original.number])
    main = page.get_by_role("main")
    actions = header(page)
    name = field(page, "Family name")
    save = actions.get_by_role("button", name="Save changes")
    review = actions.get_by_role("button", name="Review amendment")
    unsaved = "Zzexample-Unsaved"
    current = "Zzexample-Updated"

    def leave(label):
        page.evaluate(
            "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted: true}))",
            event,
        )
        expect(main).to_contain_text(f"{label} hidden after leaving the page.")
        expect(main.locator("input, textarea, form, button, a")).to_have_count(0)
        for value in (case.patient.family_name, NEW_NAME, unsaved, current):
            assert value not in page.content()

    sign_in(page, user.username, demo.password)
    saved(user, case, original, category=category, values=[("family_name", NEW_NAME)])
    page.goto(amend)
    expect(name).to_have_value(NEW_NAME)
    name.fill(unsaved)
    leave("Amendment")

    page.goto(amend)
    expect(name).to_have_value(NEW_NAME)
    name.fill(unsaved)
    field(page, "Reason").fill("")
    save.press("Enter")
    expect(field(page, "Reason")).to_have_attribute("aria-invalid", "true")
    expect(name).to_have_value(unsaved)
    leave("Amendment")

    page.goto(amend)
    name.fill(unsaved)
    saved(user, case, original, category=category, values=[("family_name", current)])
    save.press("Enter")
    expect(main.get_by_role("region", name="Your unsaved entries")).to_contain_text(unsaved)
    expect(name).to_have_value(current)
    leave("Amendment")

    page.goto(amend)
    review.press("Enter")
    expect(main.get_by_role("region", name="Review amendment")).to_contain_text(current)
    expect(main.locator("input[name=seen]")).to_have_count(1)
    field(page, "Your password").fill("Synthetic unsent password")
    leave("Amendment")

    page.goto(amend)
    review.press("Enter")
    field(page, "Your password").fill(demo.password)
    actions.get_by_role("button", name="Sign amendment").press("Enter")
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R2")).to_be_visible()
    for issue, value in ((1, case.patient.family_name), (2, current)):
        version = ReportVersion.objects.get(report__case=case, sequence=issue)
        url = reverse("reports:version", args=[version.number])
        reveals = AccessRecord.objects.filter(
            kind=AccessKind.REVEALED, object_type="reports.reportversion", object_id=str(version.pk)
        )
        page.goto(url)
        expect(main).to_contain_text(value)
        download(page, actions, version)
        expect(main).to_contain_text(value)
        leave("Report")
        assert version.content_sha256 not in page.content()
        before = reveals.count()
        page.goto(url)
        expect(main).to_contain_text(value)
        assert reveals.count() == before + 1

        # Back may restore the cleared page or take a fresh, recorded reading.
        # A restored copy must never show the previous reading on its own.
        before = reveals.count()
        page.goto(reverse("signout:case", args=[case.pk]))
        page.go_back()
        if reveals.count() == before:
            expect(main).to_contain_text("Report hidden after leaving the page.")
            assert value not in page.content()
            expect(main.get_by_role("link", name="Download PDF")).to_have_count(0)
        else:
            assert reveals.count() == before + 1
            expect(main).to_contain_text(value)
    assert page.console_errors == []


def test_pathologist_corrects_a_report_and_an_earlier_addendum(page: Page, demo, view: View):
    from cases.seed import demo_cases
    from reports.models import AmendmentDraft, ReportFile, ReportVersion

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    one, two, three, four = (f"{case.number}-R{n}" for n in range(1, 5))
    main = page.get_by_role("main")
    actions = header(page)
    amend = actions.get_by_role("link", name="Amend report")
    add = actions.get_by_role("link", name="Add addendum")
    start = actions.get_by_role("button", name="Open amendment")
    save = actions.get_by_role("button", name="Save changes")
    review = actions.get_by_role("button", name="Review amendment")
    sign = actions.get_by_role("button", name="Sign amendment")
    report = main.get_by_role("region", name="Report version", exact=True)
    selected = main.get_by_role("region", name="Report being corrected")
    reviewed = main.get_by_role("region", name="Review amendment")
    password = field(page, "Your password")
    reason = field(page, "Reason")

    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    actions.get_by_role("link", name="Sign out", exact=True).press("Enter")
    password.fill(demo.password)
    sign_button(page).press("Enter")
    expect(page.get_by_role("heading", level=1, name=one)).to_be_visible()
    original = ReportVersion.objects.get(number=one)
    original_pdf = ReportFile.objects.with_pdf().get(version=original).pdf
    add.press("Enter")
    field(page, "Addendum text").fill("Demonstration further findings.")
    actions.get_by_role("button", name="Review addendum").press("Enter")
    password.fill(demo.password)
    actions.get_by_role("button", name="Sign addendum").press("Enter")
    expect(page.get_by_role("heading", level=1, name=two)).to_be_visible()
    report.get_by_role("link", name=one, exact=True).press("Enter")

    assert_focus_ring(amend)
    amend.press("Enter")
    url = page.url
    expect(page.get_by_role("heading", level=1, name="Amend report")).to_be_visible()
    expect(selected).to_contain_text(one)
    expect(selected).to_contain_text(two)
    expect(main).not_to_contain_text(case.patient.family_name)
    check_layout(page, view, "Opening", primary=start, links=(selected.get_by_role("link"),))
    open_help(page)
    assert help_id(page) == "reports-amend"
    expect(page.locator("#vr-documentation")).to_contain_text("Correct a signed report")
    page.get_by_role("button", name="Close documentation").press("Enter")
    pick(
        field(page, "Category"),
        label="Other information relevant to care corrected (DEMO-CARE-DETAIL)",
    )
    start.press("Enter")
    expect(reason).to_be_focused()
    expect(reason).to_have_attribute("aria-invalid", "true")
    reason.fill(REASON)
    start.press("Enter")
    expect(save).to_be_visible()
    expect(review).to_have_count(0)
    expect(reason).to_have_value(REASON)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(page.locator("input[data-vr-kept]")).to_have_count(0)
    check_layout(page, view, "Editor", primary=save)

    site = field(page, "Site (A)")
    site.fill(SITE)
    field(page, "Collection time").fill("25:61")
    save.press("Enter")
    expect(field(page, "Collection time")).to_be_focused()
    expect(site).to_have_value(SITE)
    field(page, "Collection time").fill("")
    save.press("Enter")
    expect(review).to_be_visible()
    expect(main.get_by_text("Draft revision 2", exact=True)).to_be_visible()
    main.get_by_role("link", name="Cancel", exact=True).press("Enter")
    amend.press("Enter")
    expect(site).to_have_value(SITE)
    assert page.url == url
    assert AmendmentDraft.objects.get().target_id == original.pk
    check_layout(page, view, "Resumed draft", primary=review, links=(save,))
    review.press("Enter")
    expect(reviewed).to_contain_text(three)
    expect(reviewed).to_contain_text(SITE)
    expect(reviewed).to_contain_text(REASON)
    expect(main).not_to_contain_text(case.patient.family_name)
    for method in ("Print", "Fax"):
        expect(main.get_by_role("region", name="Copy recipients")).to_contain_text(method)
    edit = actions.get_by_role("link", name="Edit draft")
    check_layout(page, view, "Review", primary=sign, links=(edit,))
    edit.press("Enter")
    expect(site).to_have_value(SITE)
    review.press("Enter")
    password.fill("incorrect-for-this-journey")
    sign.press("Enter")
    expect(password).to_be_focused()
    expect(password).to_have_value("")
    expect(reviewed).to_contain_text(SITE)
    password.fill(demo.password)
    sign.press("Enter")

    expect(page.get_by_role("heading", level=1, name=three)).to_be_visible()
    expect(report).to_contain_text("Amendment signed")
    expect(main.get_by_role("region", name="Amended report", exact=True)).to_contain_text(REASON)
    back = report.get_by_role("link", name=one, exact=True)
    check_layout(page, view, "Issued correction", links=(back, amend, add))
    back.press("Enter")
    expect(report).to_contain_text("Replaced by")
    expect(amend).to_have_count(0)
    expect(add).to_have_count(0)
    expect(actions.get_by_role("link", name="Download PDF")).to_be_visible()
    check_layout(page, view, "Replaced original", links=(report.get_by_role("link", name=three),))
    report.get_by_role("link", name=two, exact=True).press("Enter")
    expect(main).to_contain_text("The added findings in this addendum remain current.")
    add.press("Enter")
    target = main.get_by_role("region", name="Report being supplemented")
    expect(target).to_contain_text(two)
    expect(target).to_contain_text(three)
    main.get_by_role("link", name="Cancel", exact=True).press("Enter")
    amend.press("Enter")
    expect(selected).to_contain_text("Unchanged addendum")
    expect(selected).to_contain_text(two)
    expect(selected).to_contain_text(three)
    pick(field(page, "Category"), label="Patient identification corrected (DEMO-PATIENT-ID)")
    reason.fill("Demonstration correction to the printed name.")
    start.press("Enter")
    main.get_by_role("button", name="Edit patient identification").press("Enter")
    name = field(page, "Family name")
    expect(name).to_have_value("")
    expect(name).to_have_attribute("autocomplete", "off")
    expect(main).not_to_contain_text(case.patient.family_name)
    check_layout(page, view, "Printed name editor", primary=save)
    name.fill(NEW_NAME)
    save.press("Enter")
    expect(name).to_have_value(NEW_NAME)
    review.press("Enter")
    expect(reviewed).to_contain_text(NEW_NAME)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(page.locator(f"input[type=hidden][value='{NEW_NAME}']")).to_have_count(0)
    password.fill(demo.password)
    sign.press("Enter")
    expect(page.get_by_role("heading", level=1, name=four)).to_be_visible()
    expect(main).to_contain_text(f"Unchanged addendum {two}")
    expect(main).to_contain_text("Demonstration further findings.")
    expect(main).to_contain_text(SITE)
    expect(main).to_contain_text(NEW_NAME)
    assert ReportFile.objects.with_pdf().get(version=original).pdf == original_pdf
    assert ReportVersion.objects.get(number=four).replaces.number == two
    report.get_by_role("link", name=case.number, exact=False).first.press("Enter")
    versions = main.get_by_role("region", name="Report versions")
    expect(versions).to_contain_text("Replaced by")
    expect(versions).to_contain_text("Amended report · Latest")
    expect(main).to_contain_text("Original case record")
    check_layout(page, view, "Signed case after corrections")
    assert page.console_errors == []
    switch_to(page, "demo_client_services", demo.password)
    assert page.goto(url).status == 403


def test_a_colleague_without_patient_access_can_correct_a_site_without_javascript(
    browser, browser_context_args, demo
):
    from django.urls import reverse
    from test_diagnosis import PASSWORD, pathologist, thumb

    from accounts.models import User
    from cases.seed import demo_cases
    from reports.models import ReportVersion
    from reports.tests.conftest import grant_sign_out, sign

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    original = sign(User.objects.get(username="demo_pathologist"), case, password=demo.password)
    colleague = grant_sign_out(pathologist("e2e_amendment_colleague"))
    size = {"width": 360, "height": 800}
    context = browser.new_context(
        **(browser_context_args | {"java_script_enabled": False, "viewport": size})
    )
    try:
        page = context.new_page()
        page.set_default_timeout(10_000)
        sign_in(page, colleague.username, PASSWORD)
        page.goto(reverse("reports:version", args=[original.number]))
        actions = header(page)
        main = page.get_by_role("main")
        expect(actions.get_by_role("link", name="Download PDF")).to_have_count(0)
        actions.get_by_role("link", name="Amend report").press("Enter")
        field(page, "Category").select_option(
            label="Other information relevant to care corrected (DEMO-CARE-DETAIL)"
        )
        field(page, "Reason").fill(REASON)
        actions.get_by_role("button", name="Open amendment").press("Enter")
        expect(main.get_by_role("button", name="Edit patient identification")).to_have_count(0)
        expect(main).not_to_contain_text(case.patient.family_name)
        field(page, "Site (A)").fill(SITE)
        actions.get_by_role("button", name="Save changes").press("Enter")
        review = actions.get_by_role("button", name="Review amendment")
        thumb(review, size, "Review amendment")
        review.press("Enter")
        expect(main.get_by_role("region", name="Review amendment")).to_contain_text(SITE)
        expect(main).not_to_contain_text(case.patient.family_name)
        thumb(actions.get_by_role("button", name="Sign amendment"), size, "Sign amendment")
        password = field(page, "Your password")
        password.fill(PASSWORD)
        password.press("Enter")
        expect(page.get_by_role("heading", level=1, name=f"{case.number}-R2")).to_be_visible()
        expect(main).not_to_contain_text(case.patient.family_name)
        assert ReportVersion.objects.get(replaces_id=original.pk).signed_by_id == colleague.pk
    finally:
        context.close()
