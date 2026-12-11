"""Correct, move or cancel a case: accessioning and client services corrects a demonstration case's
clinical history with a reason and sees the correction in its history, then cancels another case,
which then says Cancelled and leaves the grossing queue; the supervisor moves a third case to
another demonstration patient, finding it by its number, and both patients' histories name the
move by number. Desktop and phone widths, both themes. Synthetic demonstration data only."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

HISTORY = "Demonstration requisition. Corrected history: lesion present for two weeks."


def phone_check(page: Page, view: View, where: str, problems: list):
    if view.phone:
        check(page, where, problems)


def no_sideways_scroll(page: Page, view: View):
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def demo_case(reference):
    from cases.models import Case

    return Case.objects.get(is_demonstration=True, submitter_reference=reference)


def test_correct_cancel_and_move(page: Page, demo, view: View):
    from patients.models import Patient

    corrected = demo_case("DEMO-REQ-006")
    cancelled = demo_case("DEMO-REQ-005")
    moved = demo_case("DEMO-REQ-002")
    target = (
        Patient.objects.filter(is_demonstration=True, is_active=True)
        .exclude(pk=moved.patient_id)
        .order_by("pk")
        .first()
    )
    problems = []

    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/{corrected.pk}/")
    # Correct details opens in the shared form dialog over the case's page (review CC-18).
    page.get_by_role("link", name="Correct details").first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(page.get_by_role("dialog", name=re.compile("Correct details"))).to_be_visible()
    dialog.get_by_label("Clinical history").fill(HISTORY)
    dialog.get_by_label("Reason for the correction").fill("The requisition's second page.")
    phone_check(page, view, "correct details", problems)
    no_sideways_scroll(page, view)
    dialog.get_by_role("button", name="Save correction").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(re.compile(r"^Case .* corrected\."))).to_be_visible()
    main = page.get_by_role("main")
    expect(main).to_contain_text(HISTORY)
    expect(main).to_contain_text("Case details corrected")

    page.goto(f"/cases/{cancelled.pk}/")
    page.get_by_role("link", name="Cancel case").first.click()
    expect(page.get_by_role("dialog", name=re.compile("Cancel case"))).to_be_visible()
    dialog.get_by_label("Reason for cancelling").fill("The clinic withdrew the request.")
    phone_check(page, view, "cancel case", problems)
    dialog.get_by_role("button", name="Cancel case").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(re.compile(r"^Case .* cancelled\."))).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("This case was cancelled")
    expect(page.get_by_role("link", name="Correct details")).to_have_count(0)
    page.context.clear_cookies()

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/histology/grossing/")
    expect(page.get_by_role("main")).not_to_contain_text(cancelled.number)
    page.goto(f"/cases/{moved.pk}/move/")
    expect(page.get_by_role("heading", level=1, name="Move to another patient")).to_be_visible()
    page.get_by_label("Patient number or identifier").fill(target.number)
    page.get_by_role("button", name="Find patient").click()
    page.get_by_role("button", name="Continue").click()
    # A page of its own, not the form dialog: it holds reveals (core.form_surfaces, review CC-25).
    comparison = page.get_by_role("main")
    expect(comparison).to_contain_text(target.number)
    expect(page).to_have_url(re.compile(r"/move/\?shown="))
    page.get_by_label("Reason for the move").fill("The requisition named the other patient.")
    page.get_by_label("I checked that this case belongs to this patient").check()
    phone_check(page, view, "move case", problems)
    no_sideways_scroll(page, view)
    page.get_by_role("button", name="Move case").click()
    expect(page.get_by_text(re.compile(rf"moved to {re.escape(target.number)}"))).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(target.number)
    page.goto(f"/patients/{target.pk}/")
    expect(page.get_by_role("main")).to_contain_text("Case moved from another patient")
    expect(page.get_by_role("main")).to_contain_text(moved.number)
    assert not problems, "\n".join(problems)


def test_leaving_the_move_finder_clears_the_identifier_typed(page: Page, demo, view: View):
    """Review CC-10: the finder that was given an identifier's exact value is cleared when the page
    is left (pagehide), so a page kept by the browser holds no identifier."""
    from patients.models import PatientIdentifier

    if view.phone:
        pytest.skip("The clearing does not depend on the width.")
    identifier = (
        PatientIdentifier.objects.filter(is_active=True, patient__is_demonstration=True)
        .order_by("pk")
        .first()
    )
    if identifier is None:
        pytest.skip("The demonstration holds no identifier.")
    moved = demo_case("DEMO-REQ-002")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/cases/{moved.pk}/move/")
    page.get_by_label("Patient number or identifier").fill(identifier.value)
    page.get_by_role("button", name="Find patient").click()
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    field = page.locator('input[name="patient_lookup"]')
    assert not (field.count() and field.input_value() == identifier.value)
