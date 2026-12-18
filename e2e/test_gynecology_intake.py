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
        .get(submitter_reference="DEMO-REQ-006")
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
    page.get_by_role("button", name="Help", exact=True).click()
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel.get_by_text("Accession gynecologic cytology", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    first_history = history.get_by_role("group", name="Other history 1", exact=True)
    field(first_history, "History answer").fill("Synthetic context")
    conflict = page.get_by_text("Choose a gynecologic case type or clear", exact=False)
    pick(field(page, "Case type"), label=surgical.name)
    expect(conflict).to_be_visible()
    first_history.get_by_role("checkbox", name="Remove").check()
    expect(conflict).to_be_hidden()
    first_history.get_by_role("checkbox", name="Remove").uncheck()
    expect(conflict).to_be_visible()
    pick(field(page, "Case type"), label=example.case_type.name)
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
        label = part.locator("label").filter(has_text=re.compile(r"^Preparation\s*\*$"))
        expect(label.locator(".vr-req")).to_have_text("*")
        expect(part.get_by_text("Required for each gynecologic part.", exact=True)).to_be_visible()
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
    field(second_history, "History label").clear()
    field(second_history, "History answer").fill("Synthetic answer without a label")
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_role("alert").get_by_text("Check the history fields below.")).to_be_visible()
    expect(second_history.get_by_text("Give the history field a label.")).to_be_visible()
    expect(field(second_history, "History label")).to_be_focused()
    expect(field(second_history, "History answer")).to_have_value(
        "Synthetic answer without a label"
    )
    expect(field(history, "Requested adjunct tests")).to_have_value("Synthetic adjunct request")
    expect(native_select(field(b, "Preparation"))).to_have_value("liquid_based")
    field(second_history, "History label").fill("Question to confirm")
    field(second_history, "History answer").clear()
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
        .get(submitter_reference="DEMO-REQ-006")
    )
    material = example.parts.get()
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/new/?client={example.client_id}")
    field(page, "Case type").select_option(str(example.case_type_id))
    page.get_by_role("button", name="Show fields for case type", exact=True).click()
    history = page.get_by_role("group", name="Gynecologic history", exact=True)
    expect(history).to_be_visible()
    field(history, "Prior biopsy").fill("Example answer as supplied")
    first = history.get_by_role("group", name="Other history 1", exact=True)
    field(first, "History answer").fill("Synthetic partial answer")
    first.get_by_role("checkbox", name="Remove").check()
    page.get_by_role("button", name="Add history field").click()
    expect(first.get_by_role("checkbox", name="Remove")).to_be_checked()
    expect(field(first, "History answer")).to_have_value("Synthetic partial answer")
    second = history.get_by_role("group", name="Other history 2", exact=True)
    expect(field(second, "History label")).to_be_focused()
    field(second, "History label").fill("Example field to keep")
    field(page, "Patient number or identifier").fill(example.patient.number)
    page.get_by_role("button", name="Find patient", exact=True).click()
    expect(page.get_by_role("radio", name=re.compile(example.patient.number))).to_be_checked()
    expect(field(history, "Prior biopsy")).to_have_value("Example answer as supplied")
    page.get_by_role("button", name="Add part", exact=True).click()
    part_b = page.get_by_role("group", name="Part B", exact=True)
    expect(field(part_b, "Preparation")).to_have_value("")
    expect(part_b.locator("label[for$='-preparation'] .vr-req")).to_have_text("*")
    expect(part_b.get_by_text("Required for each gynecologic part.", exact=True)).to_be_visible()
    expect(field(history, "Prior biopsy")).to_have_value("Example answer as supplied")
    expect(first.get_by_role("checkbox", name="Remove")).to_be_checked()
    expect(field(second, "History label")).to_have_value("Example field to keep")
    field(page, "Collection date").fill(example.collected_on.isoformat())
    field(page, "Arrived by").select_option(label="Courier")
    field(page, "Submitter's reference").fill("E2E-GYN-INTAKE-NATIVE")
    part_a = page.get_by_role("group", name="Part A", exact=True)
    field(part_a, "Site").fill("Example source")
    field(part_a, "Procedure").select_option(str(material.procedure_id))
    field(part_a, "Fixative").select_option(str(material.fixative_id))
    field(part_a, "Preparation").select_option("smear")
    first.get_by_role("checkbox", name="Remove").uncheck()
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(first.get_by_text("Give the history field a label.")).to_be_visible()
    expect(field(first, "History label")).to_be_focused()
    expect(field(second, "History label")).to_have_value("Example field to keep")
    expect(field(part_a, "Preparation")).to_have_value("smear")
    first.get_by_role("checkbox", name="Remove").check()
    page.get_by_role("button", name="Accession case", exact=True).click()
    expect(page.get_by_text(re.compile(r"Case .* accessioned with 1 part\."))).to_be_visible()
    entry = GynecologyHistory.objects.get(case__submitter_reference="E2E-GYN-INTAKE-NATIVE")
    assert entry.other_history == [{"label": "Example field to keep", "value": ""}]
