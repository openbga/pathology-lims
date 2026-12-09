"""Patients, review round 1 (R06, R25): a revealed value is shown one at a time on a patient's
page, and a page that shows several identifying details at once (Correct details, the patients a
search by name found) forgets them when it is left, as a single reveal does. The page-hide event is
dispatched in the page itself, so the test proves the page's own clean-up, whatever a browser keeps
in its back-forward cache."""

import pytest
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_patients import FAMILY, GIVEN, PASSWORD, set_up

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = "555-0177"
HIDE = "window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))"
SHOWS = """value => document.body.innerText.includes(value)
    || Array.from(document.querySelectorAll('input')).some(input => input.value === value)"""


def recorded():
    from accounts.models import User
    from catalog.models import SexValue
    from patients.services import create_patient

    return create_patient(
        actor=User.objects.get(username="e2e_patient_keeper"),
        sex=SexValue.objects.get(code="F"),
        family_name=FAMILY,
        given_names=GIVEN,
        phone=PHONE,
        city="Exampleville",
    )


def reveals():
    from core.models import AccessKind, AccessRecord

    return AccessRecord.objects.filter(kind=AccessKind.REVEALED).count()


def test_showing_the_next_detail_hides_the_previous_one(page: Page, demo):
    set_up()
    patient = recorded()
    sign_in(page, "e2e_patient_keeper", PASSWORD)
    page.goto(f"/patients/{patient.pk}/")
    page.get_by_role("button", name="Reveal the name", exact=True).click()
    expect(page.locator("#detail-name")).to_contain_text(FAMILY)
    page.get_by_role("button", name="Reveal the phone number", exact=True).click()
    expect(page.locator("#detail-phone")).to_contain_text(PHONE)
    expect(page.locator("[data-vr-revealed]:visible")).to_have_count(1)
    expect(
        page.locator("#detail-name").get_by_role("button", name="Reveal the name")
    ).to_be_visible()
    expect(page.get_by_role("main")).not_to_contain_text(FAMILY)
    # The name again: the phone goes back, and each reveal was recorded.
    page.get_by_role("button", name="Reveal the name", exact=True).click()
    expect(page.locator("#detail-name")).to_contain_text(FAMILY)
    expect(page.locator("[data-vr-revealed]:visible")).to_have_count(1)
    expect(page.get_by_role("main")).not_to_contain_text(PHONE)
    assert reveals() == 3
    # Leaving forgets the one shown.
    page.evaluate(HIDE)
    assert not page.evaluate(SHOWS, FAMILY)


def test_leaving_correct_details_clears_the_form(page: Page, demo):
    set_up()
    patient = recorded()
    sign_in(page, "e2e_patient_keeper", PASSWORD)
    page.goto(f"/patients/{patient.pk}/correct/")
    expect(page.get_by_label("Family name")).to_have_value(FAMILY)
    assert page.evaluate(SHOWS, FAMILY) and page.evaluate(SHOWS, PHONE)
    page.evaluate(HIDE)
    assert not page.evaluate(SHOWS, FAMILY) and not page.evaluate(SHOWS, PHONE)
    expect(page.get_by_text("Hidden after leaving the page.")).to_be_visible()


def test_leaving_name_search_results_clears_them(page: Page, demo):
    set_up()
    recorded()
    sign_in(page, "e2e_patient_keeper", PASSWORD)
    page.goto("/patients/find/")
    panel = page.get_by_role("region", name="By name and date of birth")
    panel.get_by_label("Family name").fill(FAMILY[:4])
    panel.get_by_role("button", name="Find").click()
    results = page.get_by_role("region", name="Patients found")
    expect(results).to_contain_text(FAMILY)
    # What was typed is not written back into the form.
    assert page.locator("input[name='name-family_name']").input_value() == ""
    page.evaluate(HIDE)
    assert not page.evaluate(SHOWS, FAMILY)
    expect(page.get_by_text("Hidden after leaving the page.")).to_be_visible()
