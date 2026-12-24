"""Patients: client services who may see patient information records a patient with an identifier,
reveals the name and the identifier on the patient's page (an HTMX reveal that says "Reveal
recorded."), finds the patient by the identifier, and sees the values masked again after leaving the
page and coming back with Back; a histotechnologist without the permission sees the page with the
"Permission needed" notice and no value. Desktop and phone widths, both themes."""

import re

import pytest
from conftest import View
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "e2e-patients-password-5521!"
FAMILY = "Example-Rivera"
GIVEN = "Sam"
IDENTIFIER = "E2E-4821"


def no_sideways_scroll(page: Page, view: View):
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def phone_check(page: Page, view: View, where: str, problems: list):
    """The phone sweep (no sideways scroll, no control under 44 px): only on a phone."""
    if view.phone:
        check(page, where, problems)


def set_up():
    """The sex values, a patient identifier scheme and the two accounts of the journey."""
    from django.contrib.auth.models import Permission

    from catalog.models import SexValue
    from clients.models import IdentifierScheme

    for position, (code, name) in enumerate((("F", "Female"), ("M", "Male"), ("U", "Unknown"))):
        SexValue.objects.get_or_create(
            code=code,
            defaults={"name": name, "position": position, "means_unknown": code == "U"},
        )
    scheme, _ = IdentifierScheme.objects.get_or_create(
        kind="patient", code="MRN", defaults={"name": "Medical record number"}
    )
    keeper = make_user("e2e_patient_keeper", PASSWORD, "client_services")
    keeper.user_permissions.add(
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    make_user("e2e_patient_histo", PASSWORD, "histotechnologist")
    return scheme


def test_client_services_records_reveals_and_finds_a_patient(page: Page, demo, view: View):
    from patients.models import Patient

    scheme = set_up()
    problems = []
    sign_in(page, "e2e_patient_keeper", PASSWORD)
    page.goto("/patients/")
    expect(page.get_by_role("heading", level=1, name="Patients")).to_be_visible()
    phone_check(page, view, "patients list", problems)
    new = page.get_by_role("link", name="New patient").first
    new.click()

    expect(page.get_by_role("heading", level=1, name="New patient")).to_be_visible()
    field(page, "Family name").fill(FAMILY)
    field(page, "Given names").fill(GIVEN)
    pick(field(page, "Sex"), label="Female")
    field(page, "Age in years, when the date of birth is not known").fill("54")
    pick(field(page, "Identifier scheme"), label=scheme.name)
    field(page, "Identifier").fill(IDENTIFIER)
    phone_check(page, view, "new patient form", problems)
    no_sideways_scroll(page, view)
    page.get_by_role("button", name="Record patient").click()

    # The patient's page: the number, no value anywhere.
    patient = Patient.objects.get(family_name=FAMILY)
    expect(page.get_by_text(f"Patient {patient.number} recorded.")).to_be_visible()
    expect(page.get_by_role("heading", level=1, name=patient.number)).to_be_visible()
    main = page.get_by_role("main")
    expect(main).not_to_contain_text(FAMILY)
    expect(main).not_to_contain_text(IDENTIFIER)
    phone_check(page, view, "patient page, masked", problems)

    # Reveal the name, then the identifier: each is an HTMX answer in its own cell.
    page.get_by_role("button", name="Reveal the name").click()
    name_cell = page.locator("#detail-name")
    expect(name_cell).to_contain_text(f"{GIVEN} {FAMILY}")
    expect(name_cell).to_contain_text("Reveal recorded.")
    row = page.get_by_role("row").filter(has_text=scheme.name)
    expect(row).to_contain_text("····4821")
    row.get_by_role("button", name=re.compile("^Reveal")).click()
    expect(row).to_contain_text(IDENTIFIER)
    expect(row).to_contain_text("Reveal recorded.")
    phone_check(page, view, "patient page, revealed", problems)
    no_sideways_scroll(page, view)

    # Leave the page and come back with Back: the values are hidden again.
    page.goto("/patients/find/")
    expect(page.get_by_role("heading", level=1, name="Find a patient")).to_be_visible()
    page.go_back()
    expect(page.get_by_role("heading", level=1, name=patient.number)).to_be_visible()
    expect(
        page.locator("#detail-name").get_by_role("button", name="Reveal the name")
    ).to_be_visible()
    expect(main).not_to_contain_text(FAMILY)
    expect(main).not_to_contain_text(IDENTIFIER)
    expect(page.get_by_role("row").filter(has_text=scheme.name)).to_contain_text("····4821")

    # Find the patient by the identifier, written another way.
    page.goto("/patients/find/")
    panel = page.get_by_role("region", name="By patient number or identifier")
    panel.get_by_label(re.compile("^Patient number or identifier")).fill("e2e 4821")
    panel.get_by_role("button", name="Find").click()
    results = page.get_by_role("region", name=re.compile("^Patients found"))
    expect(results.get_by_role("link", name=patient.number)).to_be_visible()
    expect(page.get_by_role("main")).not_to_contain_text(FAMILY)
    phone_check(page, view, "find results", problems)
    results.get_by_role("link", name=patient.number).click()
    expect(page.get_by_role("heading", level=1, name=patient.number)).to_be_visible()
    assert not problems, "\n".join(problems)


def test_without_the_permission_the_page_shows_no_value(page: Page, demo, view: View):
    from patients.models import Patient
    from patients.services import create_patient

    scheme = set_up()
    from accounts.models import User
    from catalog.models import SexValue

    create_patient(
        actor=User.objects.get(username="e2e_patient_keeper"),
        family_name=FAMILY,
        given_names=GIVEN,
        sex=SexValue.objects.get(code="F"),
        identifiers=[(scheme, "", IDENTIFIER)],
    )
    patient = Patient.objects.get(family_name=FAMILY)
    problems = []
    sign_in(page, "e2e_patient_histo", PASSWORD)
    page.goto(f"/patients/{patient.pk}/")
    expect(page.get_by_role("heading", level=1, name=patient.number)).to_be_visible()
    main = page.get_by_role("main")
    expect(main).to_contain_text("Permission needed")
    expect(main).to_contain_text("Can view patient information")
    expect(main).not_to_contain_text(FAMILY)
    expect(main).not_to_contain_text(IDENTIFIER)
    expect(main).not_to_contain_text("····4821")
    expect(page.get_by_role("button", name=re.compile("^Reveal"))).to_have_count(0)
    expect(page.get_by_role("link", name="Correct details")).to_have_count(0)
    expect(page.get_by_role("link", name="New patient")).to_have_count(0)
    phone_check(page, view, "patient page without the permission", problems)

    # The name search is not offered, and the server refuses it.
    page.goto("/patients/find/")
    expect(page.get_by_role("region", name="By name and date of birth")).to_have_count(0)
    assert not problems, "\n".join(problems)


def test_a_sole_identifier_written_wrongly_is_corrected(page: Page, demo, view: View):
    """A patient recorded by one identifier alone, written wrongly: Correct replaces it in one
    step, so the patient stays identified, and the history names the scheme, never the value."""
    from accounts.models import User
    from catalog.models import SexValue
    from patients.models import Patient
    from patients.services import create_patient

    scheme = set_up()
    facts = create_patient(
        actor=User.objects.get(username="e2e_patient_keeper"),
        sex=SexValue.objects.get(code="U"),
        identifiers=[(scheme, "Example Hospital", "E2E-4812")],
    )
    patient = Patient.objects.get(pk=facts.pk)
    problems = []
    sign_in(page, "e2e_patient_keeper", PASSWORD)
    page.goto(f"/patients/{patient.pk}/")
    row = page.get_by_role("row").filter(has_text=scheme.name)
    expect(row).to_contain_text("····4812")
    row.get_by_role("link", name=f"Correct this {scheme.name}").click()

    expect(
        page.get_by_role("heading", level=1, name=f"Correct an identifier of {patient.number}")
    ).to_be_visible()
    main = page.get_by_role("main")
    expect(main).to_contain_text("····4812")
    expect(main).not_to_contain_text("E2E-4812")
    value = field(page, "Identifier, as it should be written")
    expect(value).to_have_value("")
    value.fill(IDENTIFIER)
    field(page, "Reason for correction").fill("Digits transposed on entry")
    phone_check(page, view, "correct identifier form", problems)
    no_sideways_scroll(page, view)
    page.get_by_role("button", name="Save correction").click()

    expect(page.get_by_text(f"Identifier corrected on {patient.number}.")).to_be_visible()
    expect(page.get_by_role("heading", level=1, name=patient.number)).to_be_visible()
    active = page.get_by_role("row").filter(has_text="····4821")
    expect(active).to_contain_text("Active")
    expect(page.get_by_role("row").filter(has_text="····4812")).to_contain_text("Inactive")
    expect(main).to_contain_text(f"Identifier corrected: {scheme.name}")
    expect(main).to_contain_text("Digits transposed on entry")
    expect(main).not_to_contain_text(IDENTIFIER)
    expect(main).not_to_contain_text("E2E-4812")
    phone_check(page, view, "patient page after the correction", problems)
    assert not problems, "\n".join(problems)


def test_an_identifier_names_the_external_system_it_comes_from(page: Page, demo, view: View):
    """Client services adds an identifier with its external system, then corrects the system."""
    from external_systems.models import ExternalSystem
    from patients.models import Patient, PatientIdentifier

    seeded = PatientIdentifier.objects.select_related("system").get(system__isnull=False)
    patient = Patient.objects.get(pk=seeded.patient_id)
    images = ExternalSystem.objects.exclude(pk=seeded.system_id).get()
    problems = []
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/patients/{patient.pk}/")
    table = page.get_by_role("region", name="Identifiers", exact=True)
    expect(table.get_by_role("row").filter(has_text=seeded.masked)).to_contain_text(
        seeded.system.name
    )
    table.get_by_role("link", name="Add identifier").click()
    expect(page.get_by_text(f"Add an identifier to {patient.number}").first).to_be_visible()
    pick(field(page, "Identifier scheme"), label="Medical record number")
    pick(field(page, "External system"), label=images.name)
    field(page, "Identifier").fill("E2E-7733")
    phone_check(page, view, "add identifier form with a system", problems)
    no_sideways_scroll(page, view)
    page.get_by_role("button", name="Add identifier").click()

    row = table.get_by_role("row").filter(has_text="····7733")
    expect(row).to_contain_text(images.name)
    phone_check(page, view, "patient page with external systems", problems)
    no_sideways_scroll(page, view)
    row.get_by_role("link", name="Correct this Medical record number").click()
    field(page, "Identifier, as it should be written").fill("E2E-7733")
    pick(field(page, "External system"), label=seeded.system.name)
    field(page, "Reason for correction").fill("Read again from the order")
    phone_check(page, view, "correct identifier form with a system", problems)
    page.get_by_role("button", name="Save correction").click()

    expect(page.get_by_text(f"Identifier corrected on {patient.number}.")).to_be_visible()
    rows = table.get_by_role("row").filter(has_text="····7733")
    expect(rows.filter(has_text=seeded.system.name)).to_contain_text("Correct")
    expect(rows.filter(has_text=images.name)).to_contain_text("Inactive")
    assert not problems, "\n".join(problems)
    assert page.console_errors == []
