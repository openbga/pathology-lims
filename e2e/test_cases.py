"""Accession two parts from a synthetic requisition through the staff interface."""

import re

import pytest
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_accession_two_parts(page, demo, view):
    from cases.models import Case
    from patients.ages import Age, age_range

    example = (
        Case.objects.filter(is_demonstration=True)
        .select_related("patient", "client", "case_type")
        .first()
    )
    assert example is not None
    problems = []
    sign_in(page, "demo_client_services", demo.password)
    page.goto("/cases/")
    expect(page.get_by_role("heading", level=1, name="Cases")).to_be_visible()
    page.get_by_role("link", name="Accession a case").first.click()
    pick(field(page, "Client organization"), label=example.client.name)
    page.get_by_role("button", name="Continue", exact=True).click()
    field(page, "Patient number or identifier").fill(example.patient.number)
    page.get_by_role("button", name="Find patient", exact=True).click()
    expect(page.get_by_role("radio", name=re.compile(example.patient.number))).to_be_checked()
    pick(field(page, "Case type"), label=example.case_type.name)
    field(page, "Collection date").fill(example.collected_on.isoformat())
    pick(field(page, "Arrived by"), label="Courier")
    page.get_by_label("Submitter's reference", exact=True).fill("DEMO-E2E-ORDER")
    page.get_by_role("button", name="Add part", exact=True).click()
    for label, site in (("B", "Right shoulder"), ("A", "Left forearm")):
        part = page.get_by_role("group", name=f"Part {label}", exact=True)
        field(part, "Site").fill(site)
        pick(field(part, "Procedure"), label="Punch biopsy")
        pick(field(part, "Fixative"), label="10% neutral buffered formalin")
        if label == "B":
            page.get_by_role("button", name="Accession case", exact=True).click()
            expect(
                page.get_by_text("Complete this part before recording the next letter.")
            ).to_be_visible()
            expect(field(part, "Site")).to_have_value("Right shoulder")
    if view.phone:
        check(page, "Accession a case", problems)
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_text(re.compile(r"Case .* accessioned with 2 parts\."))).to_be_visible()
    record = Case.objects.get(submitter_reference="DEMO-E2E-ORDER")
    expect(page.get_by_role("heading", level=1, name=record.number)).to_be_visible()
    for label in ("A", "B"):
        expect(page.get_by_role("heading", name=f"{record.number}-{label}")).to_be_visible()
    if view.phone:
        check(page, "Case with two parts", problems)
    assert not problems, problems
    cell = page.locator("#case-collection-age")
    band = age_range(record.age_range_upper_years, record.age_estimated)
    exact = str(Age(record.age_value, record.age_unit, record.age_estimated))
    expect(cell).to_contain_text(band)
    cell.get_by_role("button", name="Reveal the clinical age at collection").click()
    expect(cell.locator("[data-vr-revealed]")).to_contain_text(exact)
    page.get_by_role("button", name="Reveal the patient name").click()
    expect(page.locator("#case-patient-name")).to_contain_text(example.patient.family_name)
    expect(cell.get_by_role("button")).to_be_visible()
    expect(cell).to_contain_text(band)
    expect(cell.locator("[data-vr-revealed]")).to_have_count(0)
    page.goto("/cases/?q=DEMO-E2E-ORDER")
    expect(page.get_by_role("link", name=record.number, exact=True)).to_be_visible()
