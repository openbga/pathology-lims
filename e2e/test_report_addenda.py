"""Issue the original and an addendum for the signed-out demonstration case in the browser."""

import re

import pytest
from conftest import View
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_diagnosis import PASSWORD, check, open_review, pathologist, switch_to, thumb
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)

TEXT = "Demonstration addendum. Additional sections examined."
RESULTS = "Demonstration findings. No additional lesion identified."


def check_layout(page: Page, view: View, title: str, *, primary=None, links=()):
    problems = []
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        check(page, title, problems)
        if view.phone:
            if primary is not None:
                thumb(primary, page.viewport_size, title)
            for link in links:
                box = link.bounding_box()
                assert box is not None and min(box["height"], box["width"]) >= 44, (title, box)
    page.set_viewport_size(view.viewport)
    samples = theme_samples(page)
    assert samples["scheme"] == view.theme
    assert not (problems + contrast_failures(samples))


def test_demo_pathologist_signs_out_and_adds_to_the_selected_report(page: Page, demo, view: View):
    from cases.seed import demo_cases
    from reports.models import ReportFile, ReportVersion

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    first, second, third = (f"{case.number}-R{seq}" for seq in (1, 2, 3))
    patient_name = case.patient.family_name
    assert not ReportVersion.objects.filter(report__case=case).exists()

    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).press("Enter")
    field(page, "Your password").fill(demo.password)
    sign_button(page).press("Enter")
    expect(page.get_by_role("heading", level=1, name=first)).to_be_visible()
    first_url = page.url
    original = ReportVersion.objects.get(number=first)
    original_pdf = ReportFile.objects.with_pdf().get(version=original).pdf

    add = header(page).get_by_role("link", name="Add addendum")
    assert_focus_ring(add)
    add.press("Enter")
    start = page.url
    expect(page.get_by_role("heading", level=1, name="Add addendum")).to_be_visible()
    main = page.get_by_role("main")
    expect(main).not_to_contain_text(patient_name)
    text = field(page, "Addendum text")
    results = field(page, "Further-work results")
    expect(text).to_have_value("")
    expect(results).to_have_value("")
    expect(text).to_have_attribute("autocomplete", "off")
    expect(page.locator("input[data-vr-kept]")).to_have_count(0)
    expect(main.get_by_role("button", name="Sign addendum")).to_have_count(0)
    review = header(page).get_by_role("button", name="Review addendum")
    target_info = main.get_by_role("region", name="Report being supplemented")
    target_link = target_info.get_by_role("link", name=first, exact=True)
    check_layout(page, view, "Addendum entry", primary=review, links=(target_link,))
    open_help(page)
    assert help_id(page) == "reports-addendum"
    page.get_by_role("button", name="Close documentation").press("Enter")

    review.press("Enter")
    expect(text).to_be_focused()
    expect(text).to_have_attribute("aria-invalid", "true")
    text.fill(TEXT)
    results.fill(RESULTS)
    review.press("Enter")
    reviewed = main.get_by_role("region", name="Review addendum")
    expect(reviewed).to_contain_text(TEXT)
    expect(reviewed).to_contain_text(RESULTS)
    expect(reviewed).to_contain_text(second)
    expect(reviewed).to_contain_text(case.client.name)
    if case.site_id:
        expect(reviewed).to_contain_text(case.site.name)
    expect(main.get_by_role("region", name="Report being supplemented")).to_contain_text(first)
    copies = main.get_by_role("region", name="Copy recipients")
    for method in ("Print", "Fax"):
        expect(
            copies.get_by_role("cell", name=re.compile(rf"^(?:Method )?{method}$"))
        ).to_be_visible()
    expect(main).not_to_contain_text(patient_name)
    assert page.url == start
    sign = header(page).get_by_role("button", name="Sign addendum", exact=True)
    check_layout(page, view, "Addendum review", primary=sign, links=(target_link,))

    main.get_by_role("button", name="Edit text").press("Enter")
    expect(text).to_have_value(TEXT)
    expect(results).to_have_value(RESULTS)
    review.press("Enter")

    password = field(page, "Your password")
    password.fill("incorrect-for-this-journey")
    sign.press("Enter")
    expect(main.get_by_text("Incorrect password.")).to_be_visible()
    expect(password).to_be_focused()
    expect(password).to_have_value("")
    expect(reviewed).to_contain_text(TEXT)
    assert ReportVersion.objects.filter(report__case=case).count() == 1

    password.fill(demo.password)
    sign.press("Enter")
    expect(page.get_by_role("heading", level=1, name=second)).to_be_visible()
    added = ReportVersion.objects.get(number=second)
    assert added.supplements_id == original.pk
    assert ReportFile.objects.with_pdf().get(version=original).pdf == original_pdf

    facts = main.get_by_role("region", name="Report version", exact=True)
    expect(facts).to_contain_text("Addendum signed")
    expect(facts).to_contain_text("Latest")
    back_to_target = facts.get_by_role("link", name=first, exact=True)
    check_layout(page, view, "Signed addendum", links=(back_to_target,))
    back_to_target.press("Enter")
    expect(page.get_by_role("heading", level=1, name=first)).to_be_visible()
    expect(facts).to_contain_text("This version remains current for its findings.")

    add.press("Enter")
    text.fill("Demonstration addendum. A separate note about further work.")
    review.press("Enter")
    password.fill(demo.password)
    sign.press("Enter")
    expect(page.get_by_role("heading", level=1, name=third)).to_be_visible()
    back_to_target.press("Enter")
    siblings = tuple(facts.get_by_role("link", name=n, exact=True) for n in (second, third))
    case_link = facts.get_by_role("link", name=re.compile(rf"^{case.number}\b(?!-)"))
    check_layout(page, view, "Two addenda to the original", links=(*siblings, case_link))

    siblings[0].press("Enter")
    add.press("Enter")
    target_of_later = target_info.get_by_role("link", name=second, exact=True)
    original_of_later = target_info.get_by_role("link", name=first, exact=True)
    check_layout(
        page,
        view,
        "Later target and original",
        primary=review,
        links=(target_of_later, original_of_later),
    )
    target_of_later.press("Enter")
    case_link.press("Enter")
    versions = main.get_by_role("region", name="Report versions")
    expect(versions).to_contain_text("Original · Supplemented")
    expect(versions).to_contain_text("Addendum · Latest")
    expect(
        main.get_by_text(f"Signed out by {original.signoff.signer_name}", exact=False)
    ).to_be_visible()
    expect(header(page).get_by_role("link", name="Add a diagnosis")).to_have_count(0)
    addendum_row = versions.locator("tbody tr").nth(1)
    version_link = addendum_row.get_by_role("link", name=second, exact=True)
    supplement_link = addendum_row.get_by_role("link", name=re.compile(rf"{first}$"))
    check_layout(page, view, "Signed case review", links=(version_link, supplement_link))
    assert page.console_errors == []

    switch_to(page, "demo_client_services", demo.password)
    page.goto(first_url)
    expect(header(page).get_by_role("link", name="Add addendum")).to_have_count(0)
    assert page.goto(start).status == 403


def test_addendum_has_native_submit_actions_without_javascript(browser, browser_context_args, demo):
    from django.contrib.auth.models import Group
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from reports.models import ReportVersion
    from reports.tests.conftest import grant_sign_out, sign

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    author = User.objects.get(username="demo_pathologist")
    original = sign(author, case, password=demo.password)
    colleague = grant_sign_out(pathologist("e2e_addendum_colleague"))
    colleague.groups.add(Group.objects.get(name="client_services"))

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
        expect(actions.get_by_role("link", name="Download PDF")).to_have_count(0)
        expect(actions.get_by_role("link", name="Report delivery")).to_be_visible()
        expect(actions.locator(".btn-primary")).to_have_count(1)
        add = actions.get_by_role("link", name="Add addendum")
        expect(add).to_have_class("btn btn-primary")
        thumb(add, size, "Add addendum")
        add.press("Enter")

        review = actions.get_by_role("button", name="Review addendum")
        thumb(review, size, "Review addendum")
        review.press("Enter")
        text = field(page, "Addendum text")
        expect(text).to_have_attribute("aria-invalid", "true")
        text.fill(TEXT)
        field(page, "Further-work results").fill(RESULTS)
        review.press("Enter")
        expect(page.get_by_role("region", name="Review addendum")).to_contain_text(TEXT)

        issue = actions.get_by_role("button", name="Sign addendum")
        thumb(issue, size, "Sign addendum")
        password = field(page, "Your password")
        password.fill(PASSWORD)
        password.press("Enter")
        expect(page.get_by_role("heading", level=1, name=f"{case.number}-R2")).to_be_visible()
        issued = ReportVersion.objects.get(supplements_id=original.pk)
        assert issued.signed_by_id == colleague.pk
    finally:
        context.close()
