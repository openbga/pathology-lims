"""Emergency access: the demonstration's billing account (Can use emergency access, not Can view
patient information) starts emergency access on a case with a reason, reveals the patient's name
(an HTMX reveal that says "Reveal recorded."), ends it, and the Reveal is gone; the demonstration's
administrator finds the use awaiting review and records the review. Desktop and phone widths, both
themes. Synthetic demonstration data only."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

EXPLANATION = "The on-call clinician phoned about an urgent finding; nobody else is in."


def phone_check(page: Page, view: View, where: str, problems: list):
    if view.phone:
        check(page, where, problems)


def no_sideways_scroll(page: Page, view: View):
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def test_emergency_access_from_start_to_review(page: Page, demo, view: View):
    from cases.models import Case
    from emergency.models import EmergencyUse

    case = Case.objects.get(submitter_reference="DEMO-REQ-007")
    patient = case.patient
    name = f"{patient.given_names} {patient.family_name}".strip()
    problems = []

    sign_in(page, "demo_billing", demo.password)
    page.goto(f"/cases/{case.pk}/")
    expect(page.get_by_role("heading", level=1, name=case.number)).to_be_visible()
    main = page.get_by_role("main")
    expect(main).not_to_contain_text(name)
    expect(page.get_by_role("button", name=re.compile("Reveal the patient name"))).to_have_count(0)
    page.get_by_role("link", name="Use emergency access").first.click()

    # The start opens in the shared form dialog over the case's page.
    dialog = page.locator("#vr-form-dialog")
    expect(page.get_by_role("dialog", name=re.compile("Emergency access"))).to_be_visible()
    expect(dialog).to_contain_text("60 minutes")
    expect(dialog).to_contain_text("demonstration value")
    dialog.get_by_role("radio", name="Reporting a critical or urgent finding").check()
    dialog.get_by_label("In your own words").fill(EXPLANATION)
    phone_check(page, view, "start emergency access", problems)
    no_sideways_scroll(page, view)
    dialog.get_by_role("button", name="Start emergency access").click()
    expect(dialog).to_be_hidden()

    expect(page.get_by_text(re.compile("^Emergency access started"))).to_be_visible()
    expect(page.get_by_role("heading", level=1, name=case.number)).to_be_visible()
    expect(main).to_contain_text("is in force until")
    expect(main).not_to_contain_text(name)
    page.get_by_role("button", name=re.compile("Reveal the patient name")).click()
    cell = page.locator("#case-patient-name")
    expect(cell).to_contain_text(name)
    expect(cell).to_contain_text("Reveal recorded.")
    phone_check(page, view, "case during emergency access", problems)
    no_sideways_scroll(page, view)

    page.get_by_role("button", name="End emergency access").click()
    expect(page.get_by_text(re.compile("^Emergency access ended"))).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("Reveal the patient name"))).to_have_count(0)
    expect(page.get_by_role("main")).not_to_contain_text(name)
    use = EmergencyUse.objects.get(case=case)
    page.context.clear_cookies()  # a new sign-in, as another person

    sign_in(page, "demo_admin", demo.password)
    page.goto("/emergency-access/?status=awaiting")
    expect(page.get_by_role("heading", level=1, name="Emergency access")).to_be_visible()
    phone_check(page, view, "emergency access list", problems)
    page.get_by_role("link", name=use.number).click()
    expect(
        page.get_by_role("heading", level=1, name=f"Emergency access {use.number}")
    ).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(EXPLANATION)
    expect(page.get_by_role("main")).to_contain_text("The patient's name or age at collection")
    expect(page.get_by_role("main")).not_to_contain_text(name)
    page.get_by_role("radio", name="Appropriate", exact=True).check()
    page.get_by_label("What you checked and found").fill("Asked the clinician; the call held.")
    phone_check(page, view, "emergency access review", problems)
    no_sideways_scroll(page, view)
    page.get_by_role("button", name="Record review").click()
    expect(page.get_by_text("Review recorded.")).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Reviewed: Appropriate")
    assert not problems, "\n".join(problems)
