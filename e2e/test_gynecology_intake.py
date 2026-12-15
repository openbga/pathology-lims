"""Transcribe synthetic gynecologic history and accession two preparations."""

import re

import pytest
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

from cases.models import Case
from catalog.models import CaseKind, CaseType
from cytology.models import GynecologyHistory

pytestmark = pytest.mark.django_db(transaction=True)


def test_gynecologic_accession_preserves_answers_and_numbers_parts(page, demo, view):
    example = (
        Case.objects.filter(is_demonstration=True, case_type__kind=CaseKind.GYN_CYTOLOGY)
        .select_related("patient", "case_type")
        .get()
    )
    material = example.parts.select_related("procedure", "fixative").get()
    surgical = CaseType.objects.get(code="SURG")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/new/?client={example.client_id}")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("group", name="Gynecologic history", exact=True)).to_be_hidden()

    pick(field(page, "Case type"), label=example.case_type.name)
    history = page.get_by_role("group", name="Gynecologic history", exact=True)
    expect(history).to_be_visible()
    field(history, "Last menstrual period").fill("Early last month, as reported")
    expect(field(history, "Prior abnormal reports")).to_have_value("")
    field(history, "Requested adjunct tests").fill("Synthetic adjunct request")
    field(history, "History label").fill("Requisition context")
    field(history, "History answer").fill("Synthetic context")

    pick(field(page, "Case type"), label=surgical.name)
    expect(page.get_by_text("Choose a gynecologic case type or clear", exact=False)).to_be_visible()
    expect(field(history, "Last menstrual period")).to_have_value("Early last month, as reported")
    pick(field(page, "Case type"), label=example.case_type.name)
    page.get_by_role("button", name="Add history field", exact=True).click()
    second_history = history.get_by_role("group", name="Other history 2", exact=True)
    expect(field(second_history, "History label")).to_be_focused()
    field(second_history, "History label").fill("Question to confirm")

    field(page, "Patient number or identifier").fill(example.patient.number)
    page.get_by_role("button", name="Find patient", exact=True).click()
    expect(page.get_by_role("radio", name=re.compile(example.patient.number))).to_be_checked()
    expect(field(history, "Requested adjunct tests")).to_have_value("Synthetic adjunct request")
    field(page, "Collection date").fill(example.collected_on.isoformat())
    pick(field(page, "Arrived by"), label="Courier")
    field(page, "Submitter's reference").fill("E2E-GYN-INTAKE")
    page.get_by_role("button", name="Add part", exact=True).click()
    for letter in ("A", "B"):
        part = page.get_by_role("group", name=f"Part {letter}", exact=True)
        field(part, "Site").fill(f"Synthetic source {letter}")
        pick(field(part, "Procedure"), label=material.procedure.name)
        pick(field(part, "Fixative"), label=material.fixative.name)
        expect(native_select(field(part, "Preparation"))).to_have_value("")
    a = page.get_by_role("group", name="Part A", exact=True)
    b = page.get_by_role("group", name="Part B", exact=True)
    pick(field(a, "Preparation"), label="Conventional")
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(b.get_by_text("Choose a preparation for this part.")).to_be_visible()
    expect(field(b, "Preparation")).to_be_focused()
    expect(field(b, "Site")).to_have_value("Synthetic source B")
    expect(field(second_history, "History label")).to_have_value("Question to confirm")
    expect(native_select(field(a, "Preparation"))).to_have_value("smear")
    pick(field(b, "Preparation"), label="Liquid-based")
    if view.phone:
        problems = []
        check(page, "Gynecologic accession", problems)
        assert not problems, problems
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_text(re.compile(r"Case .* accessioned with 2 parts\."))).to_be_visible()
    recorded = Case.objects.get(submitter_reference="E2E-GYN-INTAKE")
    entry = GynecologyHistory.objects.get(case=recorded)
    assert [
        (part.designator, entry.preparations[str(part.pk)])
        for part in recorded.parts.order_by("sequence")
    ] == [("A", "smear"), ("B", "liquid_based")]
    assert entry.last_menstrual_period == "Early last month, as reported"
    assert entry.prior_abnormal_reports == ""
    assert entry.other_history == [
        {"label": "Requisition context", "value": "Synthetic context"},
        {"label": "Question to confirm", "value": ""},
    ]
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_gynecologic_accession_redraw_without_javascript(page, demo):
    example = (
        Case.objects.filter(is_demonstration=True, case_type__kind=CaseKind.GYN_CYTOLOGY)
        .select_related("patient", "case_type")
        .first()
    )
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/new/?client={example.client_id}")
    field(page, "Case type").select_option(str(example.case_type_id))
    page.get_by_role("button", name="Show fields for case type", exact=True).click()
    history = page.get_by_role("group", name="Gynecologic history", exact=True)
    expect(history).to_be_visible()
    field(history, "Prior biopsy").fill("Example answer as supplied")
    field(page, "Patient number or identifier").fill(example.patient.number)
    page.get_by_role("button", name="Find patient", exact=True).click()
    expect(page.get_by_role("radio", name=re.compile(example.patient.number))).to_be_checked()
    expect(field(history, "Prior biopsy")).to_have_value("Example answer as supplied")
    page.get_by_role("button", name="Add part", exact=True).click()
    part_b = page.get_by_role("group", name="Part B", exact=True)
    expect(field(part_b, "Preparation")).to_have_value("")
    expect(field(history, "Prior biopsy")).to_have_value("Example answer as supplied")
