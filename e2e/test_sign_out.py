"""Sign out a case and read its report (the reports app), in the browser: the case's pathologist
opens Sign out from the Pathologist page, reads the report as it will be issued, signs with their
password and lands on the version's page; a wrong password is named and keeps nothing; the
Pathologist page then says the case is signed out and lists the version; the pages fit a phone
(dark) and a desktop (light), with the primary action in the thumb bar. Rendering the PDF needs
WeasyPrint's libraries. Synthetic data only."""

import re

import pytest
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import (
    LAYOUTS,
    PASSWORD,
    assigned_case,
    check,
    draft,
    open_review,
    pathologist,
    thumb,
)

pytestmark = pytest.mark.django_db(transaction=True)


def signer(username: str):
    """A pathologist who may sign out cases and view patient information."""
    from django.contrib.auth.models import Permission

    from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY

    person = pathologist(username)
    for codename in (SIGN_OUT_CAPABILITY, PATIENT_CAPABILITY):
        person.user_permissions.add(
            Permission.objects.get(codename=codename, content_type__app_label="accounts")
        )
    return person


def drafted_case(reference: str, person):
    case = assigned_case(reference, person)
    draft(case, person, "A", "Compound melanocytic nevus.", microscopic="Nests of melanocytes.")
    draft(case, person, "B", "Seborrheic keratosis.")
    return case


def header(page: Page):
    return page.locator(".vr-page-actions")


def sign_button(page: Page):
    return page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True)


def test_the_pathologist_signs_out_and_reads_the_issued_version(page: Page, demo):
    person = signer("e2e_sign_out_author")
    case = drafted_case("E2E-SIGN-OUT", person)
    number = f"{case.number}-R1"

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"Sign out {case.number}")).to_be_visible()
    expect(page.get_by_role("region", name="Diagnosis", exact=True)).to_contain_text(
        "Compound melanocytic nevus."
    )
    expect(page.get_by_role("region", name="Sign out", exact=True)).to_contain_text(number)

    # A wrong password: named, nothing signed, nothing typed drawn back.
    field(page, "Your password").fill("not-the-password-4410")
    sign_button(page).click()
    expect(page.get_by_text("Incorrect password.")).to_be_visible()
    expect(field(page, "Your password")).to_have_value("")
    from reports.models import ReportVersion

    assert not ReportVersion.objects.exists()

    field(page, "Your password").fill(PASSWORD)
    sign_button(page).click()
    expect(page.get_by_role("heading", level=1, name=number)).to_be_visible()
    done = f"Case {case.number} signed out. Report {number} is issued."
    expect(page.get_by_text(done)).to_be_visible()
    expect(page.get_by_text("This is the report exactly as it was signed")).to_be_visible()
    expect(header(page).get_by_role("link", name="Download PDF")).to_be_visible()

    page.get_by_role("link", name=case.number, exact=True).first.click()
    expect(page.get_by_text(re.compile(r"Signed out by"))).to_be_visible()
    versions = page.get_by_role("region", name="Report versions")
    expect(versions.get_by_role("link", name=number, exact=True)).to_be_visible()
    expect(header(page).get_by_role("link", name="Sign out", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Add a diagnosis")).to_have_count(0)
    assert page.console_errors == []


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_sign_out_pages_fit_the_screen(page: Page, demo, layout):
    size, theme = layout
    phone = size["width"] < 576
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    person = signer("e2e_sign_out_layout")
    case = drafted_case("E2E-SIGN-OUT-LAYOUT", person)
    problems = []

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    start = header(page).get_by_role("link", name="Sign out", exact=True)
    expect(start).to_be_visible()
    check(page, "Pathologist page", problems)
    if phone:
        thumb(start, size, "Sign out")
    start.click()
    expect(page.get_by_role("heading", level=1, name=f"Sign out {case.number}")).to_be_visible()
    check(page, "Sign page", problems)

    field(page, "Your password").fill(PASSWORD)
    sign_button(page).click()
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    check(page, "Version page", problems)
    download = header(page).get_by_role("link", name="Download PDF")
    expect(download).to_be_visible()
    if phone:
        thumb(download, size, "Download PDF")

    page.goto(f"/review/cases/{case.pk}/")
    expect(page.get_by_role("region", name="Report versions")).to_be_visible()
    check(page, "Signed-out Pathologist page", problems)
    assert problems == []
    assert page.console_errors == []
