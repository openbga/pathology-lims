"""Accession a clinical case with its specimens, read it, correct a specimen and open its container
labels: with the keyboard where the fields change, at desktop and phone widths in both themes.
Synthetic data only."""

import re

import pytest
from accessibility import violations
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_consultation_intake import button, find_patient
from test_phone_layout import check

from cases.models import Case
from cases.tests.conftest import PASSWORD
from cases.tests.conftest import clinic as clinic
from cases.tests.conftest import female as female
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import patient as patient
from cases.tests.conftest import routine as routine
from cases.tests.conftest import supervisor as supervisor
from cases.tests.conftest import surgical as surgical
from cases.tests.test_clinical_cases import clinical as clinical
from cases.tests.test_clinical_cases import serum as serum
from cases.tests.test_clinical_cases import urine as urine

pytestmark = pytest.mark.django_db(transaction=True)
REASON = "The tube was read wrongly at receipt."


def test_a_clinical_case_from_accession_to_correction(
    view, page, make_user, clinic, patient, routine, surgical, clinical, serum, urine
):
    problems = []

    def look(where):
        assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
        problems.extend(f"{where}: {problem}" for problem in violations(page))
        if view.phone:
            check(page, where, problems)

    person = make_user("bench", "supervisor", "client_services")
    sign_in(page, person.username, PASSWORD)
    page.goto(f"/cases/new/?client={clinic.pk}")
    find_patient(page, patient)
    # Tissue already entered is kept until the person says to discard it.
    part = page.get_by_role("group", name="Part A", exact=True)
    field(part, "Site").fill("Example tissue")
    pick(field(page, "Case type"), str(clinical.pk))
    button(page, "Show fields for case type").press("Enter")
    expect(field(part, "Site")).to_have_value("Example tissue")
    button(page, "Discard material entries and change case type").press("Enter")
    expect(field(part, "Specimen type")).to_be_visible()
    expect(part.get_by_label("Procedure")).to_have_count(0)

    field(page, "Collection date").fill(timezone.localdate().isoformat())
    pick(field(page, "Arrived by"), "courier")
    pick(field(part, "Specimen type"), str(serum.pk))
    field(part, "Containers").fill("2")
    button(page, "Add part").press("Enter")
    second = page.get_by_role("group", name="Part B", exact=True)
    field(second, "Site").fill("Midstream")
    look("accession")
    button(page, "Accession case").press("Enter")
    expect(second.get_by_text("This field is required.", exact=True)).to_be_visible()
    pick(field(second, "Specimen type"), str(urine.pk))
    button(page, "Accession case").press("Enter")

    main = page.get_by_role("main")
    expect(page).to_have_url(re.compile(r"/cases/\d+/$"))
    case = Case.objects.get()
    assert case.number.startswith("L")
    for shown in ("Serum", "Urine", "Midstream"):
        expect(main).to_contain_text(shown)
    for absent in ("Fixative", "Laterality"):
        expect(main).not_to_contain_text(absent)
    look("case")

    page.get_by_role("link", name="Correct part B").click()
    dialog = page.get_by_role("dialog")
    pick(field(dialog, "Specimen type"), str(serum.pk))
    field(dialog, "Reason for the correction").fill(REASON)
    look("correct part")
    button(dialog, "Save correction").click()
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Part corrected")

    page.goto(f"/cases/{case.pk}/")
    page.get_by_role("link", name="Print labels").first.click()
    expect(page.get_by_role("link", name="Container labels")).to_be_visible()
    expect(page.get_by_role("link", name="Cassette labels")).to_have_count(0)
    look("labels")
    assert not problems, "\n".join(problems)
