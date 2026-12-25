"""A laboratory supervisor adds a clinical test with a number and a choice as result fields, and
reads the versions those changes kept; the new pages and forms on phones, in both themes."""

import re

import pytest
from conftest import View
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

TESTS = "/reference-data/clinical-tests/"
CLINICAL_TEST_DIALOGS = {
    f"catalog:{kind}-{action}"
    for kind in ("clinical-section", "specimen-type", "unit", "clinical-test", "result-field")
    for action in ("create", "edit")
}


def open_form(page: Page, name: str, title: str | None = None):
    page.get_by_role("link", name=name, exact=True).first.press("Enter")
    dialog = page.get_by_role("dialog", name=title or name, exact=True)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def test_supervisor_sets_up_a_test_and_reads_its_versions(page: Page, demo, view: View):
    from catalog.models import ClinicalTest

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(TESTS)
    expect(page.get_by_role("heading", level=1, name="Clinical tests")).to_be_visible()
    tabs = page.get_by_role("navigation", name="Clinical test lists")
    expect(tabs.get_by_role("link", name="Tests", exact=True)).to_have_attribute(
        "aria-current", "page"
    )

    dialog = open_form(page, "New clinical test")
    field(dialog, "Name").fill("Example iron")
    field(dialog, "Code").fill("e2e-iron")
    pick(field(dialog, "Section"), label="Chemistry")
    pick(field(dialog, "Specimen types"), label=["Serum", "Heparin plasma"])
    dialog.get_by_role("button", name="Create clinical test").click()
    expect(page.get_by_text("Example iron added.")).to_be_visible()
    expect(page.get_by_text("No result fields yet")).to_be_visible()

    # Each result type shows its own details only.
    dialog = open_form(page, "Add result field", "New result field")
    expect(field(dialog, "Decimal places")).to_be_hidden()
    expect(field(dialog, "Choices")).to_be_hidden()
    field(dialog, "Name").fill("Iron level")
    field(dialog, "Code").fill("fe")
    pick(field(dialog, "Result type"), label="Number")
    expect(field(dialog, "Choices")).to_be_hidden()
    pick(field(dialog, "Unit"), label="mmol/L (Millimoles per liter)")
    dialog.get_by_role("button", name="Add result field").click()
    expect(dialog.get_by_text("Give the decimal places a number is reported with.")).to_be_visible()
    expect(field(dialog, "Name")).to_have_value("Iron level")
    field(dialog, "Decimal places").fill("1")
    dialog.get_by_role("button", name="Add result field").click()
    expect(page.get_by_text("mmol/L, 1 decimal place")).to_be_visible()

    dialog = open_form(page, "Add result field", "New result field")
    field(dialog, "Name").fill("Appearance")
    field(dialog, "Code").fill("look")
    pick(field(dialog, "Result type"), label="Choice from a list")
    expect(field(dialog, "Decimal places")).to_be_hidden()
    field(dialog, "Choices").fill("Clear\nHazy")
    dialog.get_by_role("button", name="Add result field").click()
    expect(page.get_by_text("Clear, Hazy")).to_be_visible()

    dialog = open_form(page, "Edit Appearance")
    field(dialog, "Choices").fill("Clear\nHazy\nCloudy")
    field(dialog, "Reason for change").fill("A third choice")
    dialog.get_by_role("button", name="Save changes").click()
    versions = page.get_by_role("region", name=re.compile("^Versions"))
    expect(versions.get_by_role("link", name="Version 4")).to_be_visible()
    expect(versions.get_by_text("A third choice")).to_be_visible()

    versions.get_by_role("link", name="Version 3").click()
    expect(page.get_by_role("heading", level=1, name="Example iron, version 3")).to_be_visible()
    expect(page.get_by_text("Earlier version").first).to_be_visible()
    expect(page.get_by_text("Clear, Hazy", exact=True)).to_be_visible()
    test = ClinicalTest.objects.get(code="E2E-IRON")
    expect(page.get_by_text(test.versions.get(sequence=3).data_sha256)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_clinical_test_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from catalog.models import ClinicalTest

    test = ClinicalTest.objects.get(code="CBC")
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        TESTS,
        "/reference-data/clinical-sections/",
        "/reference-data/specimen-types/",
        "/reference-data/units/",
        f"{TESTS}{test.pk}/",
        f"{TESTS}{test.pk}/versions/2/",
        f"{TESTS}{test.pk}/edit/",
        f"{TESTS}{test.pk}/fields/new/",
        f"{TESTS}{test.pk}/fields/{test.fields.first().pk}/edit/",
        f"/reference-data/clinical-sections/{test.section_id}/",
        "/reference-data/units/new/",
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)


def test_each_form_opens_by_its_address_and_cancel_leaves_it(page: Page, demo):
    from catalog.models import ClinicalTest

    test = ClinicalTest.objects.get(code="GLU")
    result = test.fields.get()
    serum = test.specimen_types.get(code="SERUM")
    record = f"{TESTS}{test.pk}/"
    sign_in(page, "demo_supervisor", demo.password)
    forms = [
        ("clinical-test-create", f"{TESTS}new/", "New clinical test", TESTS),
        ("clinical-test-edit", f"{record}edit/", "Edit Glucose", record),
        ("result-field-create", f"{record}fields/new/", "New result field", record),
        ("result-field-edit", f"{record}fields/{result.pk}/edit/", "Edit Glucose", record),
    ]
    for route, noun, row in (
        ("clinical-section", "clinical section", test.section),
        ("specimen-type", "specimen type", serum),
        ("unit", "unit", result.unit),
    ):
        rows = f"/reference-data/{route}s/"
        forms += [
            (f"{route}-create", f"{rows}new/", f"New {noun}", rows),
            (f"{route}-edit", f"{rows}{row.pk}/edit/", f"Edit {row.name}", f"{rows}{row.pk}/"),
        ]
    assert {f"catalog:{name}" for name, *_ in forms} == CLINICAL_TEST_DIALOGS
    for _name, path, title, destination in forms:
        check_direct_form_dialog(page, path, title=title, destination=destination)
