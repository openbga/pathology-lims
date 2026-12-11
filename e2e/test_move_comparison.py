"""Move to another patient is a page of its own, not the shared form dialog: it holds reveals, and a
page with reveal controls in it is not a plain editing form (core.form_surfaces). A supervisor who
holds Can view patient information reveals each patient's name and date of birth in the comparison
and reads the answer in its cell, each reveal recorded once (review CC-25); after Confirm it is
you, the page opens again on the comparison this tab was drawing, whatever another tab chose
meanwhile, because the comparison is in the page's own address (review CC-17). The independent
review's Chromium reproductions, adopted for the page (they opened a dialog). Synthetic
demonstration data only."""

import re

import pytest
from django.urls import reverse
from django.utils.formats import date_format
from helpers import sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

COMPARISON = re.compile(r"/cases/\d+/move/\?shown=")


def records():
    """The demonstration case moved here, its patient and two other active patients."""
    from cases.models import Case
    from cases.seed import demo_cases
    from patients.models import Patient

    case = Case.objects.get(pk=demo_cases(["DEMO-REQ-002"])["DEMO-REQ-002"].pk)
    patient = Patient.objects.get(pk=case.patient_id)
    others = list(
        Patient.objects.filter(is_demonstration=True, is_active=True)
        .exclude(pk=case.patient_id)
        .order_by("pk")[:2]
    )
    return case, patient, *others


def open_comparison(page: Page, case, destination):
    """From the case's page: More, Move to another patient (a page, not a dialog), find the
    destination by its number and continue to the comparison."""
    page.goto(f"/cases/{case.pk}/")
    actions = page.locator(".vr-page-actions")
    actions.get_by_role("button", name="More", exact=True).click()
    actions.get_by_role("link", name="Move to another patient").click()
    expect(page).to_have_url(re.compile(rf"/cases/{case.pk}/move/$"))
    expect(page.get_by_role("heading", level=1, name="Move to another patient")).to_be_visible()
    expect(page.get_by_role("dialog", name="Move to another patient")).to_have_count(0)
    return compare(page, destination)


def compare(page: Page, destination):
    main = page.get_by_role("main")
    main.get_by_label("Patient number or identifier").fill(destination.number)
    main.get_by_role("button", name="Find patient").click()
    expect(main.locator('input[name="patient"]:checked')).to_have_count(1)
    main.get_by_role("button", name="Continue").click()
    expect(main.get_by_label("Reason for the move")).to_be_visible()
    expect(main).to_contain_text(destination.number)
    # The comparison's own address is in the address bar (data-vr-address).
    expect(page).to_have_url(COMPARISON)
    return main


@pytest.mark.parametrize("side", ["from", "to"])
@pytest.mark.parametrize("detail", ["name", "birth-date"])
def test_the_comparison_shows_each_answer_it_reveals(page: Page, demo, side, detail):
    from core.models import AccessKind, AccessRecord

    case, patient, other, _third = records()
    target = patient if side == "from" else other
    expected = (
        " ".join(v for v in (target.given_names, target.family_name) if v)
        if detail == "name"
        else date_format(target.birth_date, "DATE_FORMAT")
    )
    reads = AccessRecord.objects.filter(
        account__username="demo_supervisor",
        kind=AccessKind.REVEALED,
        object_type="patients.patient",
        object_id=str(target.pk),
    )
    before = reads.count()
    route = reverse("patients:reveal", args=[target.pk, detail])
    sign_in(page, "demo_supervisor", demo.password)
    main = open_comparison(page, case, other)
    cell = main.locator(f"#move-{side}-{detail}")
    with page.expect_response(
        lambda r: r.url.endswith(route) and r.request.method == "POST"
    ) as response:
        cell.get_by_role("button").click()
    assert response.value.status == 200 and expected in response.value.text()
    expect(cell).to_contain_text(expected)
    expect(page.get_by_text("The form could not be loaded or saved.")).to_have_count(0)
    assert reads.count() == before + 1, "The answer shown must be recorded once."


@pytest.mark.confirmation
def test_confirm_it_is_you_returns_to_this_tabs_comparison(page: Page, demo):
    from core.models import RevealConfirmationRule

    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    case, patient, other, third = records()
    sign_in(page, "demo_supervisor", demo.password)
    open_comparison(page, case, other)
    page.get_by_role("main").locator("#move-from-name").get_by_role("button").click()
    expect(page.get_by_role("heading", level=1, name="Confirm it is you")).to_be_visible()
    # Meanwhile a second tab of the same browser compares the case with another patient.
    second = page.context.new_page()
    second.goto(f"/cases/{case.pk}/move/")
    expect(compare(second, third)).to_contain_text(third.number)
    second.close()
    page.get_by_label("Your password").fill(demo.password)
    page.get_by_role("button", name="Confirm", exact=True).click()
    page.wait_for_function("() => !document.querySelector('input[name=confirm_password]')")
    expect(page).to_have_url(COMPARISON)
    main = page.get_by_role("main")
    expect(main).to_contain_text(patient.number)
    expect(main).to_contain_text(other.number)
    expect(main).not_to_contain_text(third.number)
    expect(main.locator("#move-from-name").get_by_role("button")).to_be_visible()
