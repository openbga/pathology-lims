"""Outside intake with keyboard redraws, responsive history and native form controls."""

import pytest
from django.utils import timezone
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

from cases.tests.conftest import PASSWORD
from cases.tests.conftest import female as female
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import patient as patient
from cases.tests.conftest import routine as routine
from cases.tests.conftest import supervisor as supervisor
from cases.tests.conftest import surgical as surgical
from cases.tests.conftest import viewer_accessioner as viewer_accessioner
from consultations.models import ReceiptLine, SourceRevision
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site

pytestmark = pytest.mark.django_db(transaction=True)
DIAGNOSIS = "  Example transcription from outside.\n  Second line.  "
MARKING = "  Ref  017  "


@pytest.fixture
def staff_page(page, viewer_accessioner, routine):
    sign_in(page, viewer_accessioner.username, PASSWORD)
    page.goto("/cases/new/")
    return page


def find_patient(page, patient):
    field(page, "Patient number or identifier").fill(patient.number)
    page.get_by_role("button", name="Find patient", exact=True).press("Enter")
    expect(page.get_by_role("radio", name=patient.number, exact=False)).to_be_checked()


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def choose(page, label, *, value=None, name=None, native=False):
    control = field(page, label)
    if native:
        control.select_option(value, label=name)
    else:
        pick(control, value, label=name)


def outside_details(page, location, pathologist, site, *, native=False):
    section = page.get_by_role("group", name="Referring laboratory", exact=True)
    choose(section, "Site", value=str(site.pk), native=native)
    button(page, "Show referring pathologists").press("Enter")
    choose(page, "Referring pathologist", value=str(pathologist.pk), native=native)
    field(page, "Outside case number").fill("EX/017-B")
    field(page, "Outside diagnosis as supplied").fill(DIAGNOSIS)
    field(page, "Collection date").fill(timezone.localdate().isoformat())
    choose(page, "Arrived by", value="mail", native=native)
    choose(page, "Initial location", value=str(location.revisions.get().pk), native=native)


def test_review_and_read_outside_receipt(
    view,
    staff_page,
    referring_lab,
    patient,
    surgical,
    consultation_type,
    receiving_location,
    referring_pathologist,
    referring_site,
):
    page = staff_page
    choose(page, "Client organization", name=referring_lab.name)
    button(page, "Continue").press("Enter")
    find_patient(page, patient)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    choose(page, "Case type", value=str(consultation_type.pk))
    button(page, "Accession case").press("Enter")
    item = page.get_by_role("group", name="Received item 1", exact=True)
    expect(item).to_be_visible()
    choose(page, "Case type", value=str(surgical.pk))
    button(page, "Show fields for case type").press("Enter")
    expect(page.get_by_role("group", name="Part A", exact=True)).to_be_visible()
    expect(page.get_by_text("Discard material entries and change case type")).to_be_hidden()

    choose(page, "Case type", value=str(consultation_type.pk))
    button(page, "Show fields for case type").press("Enter")
    outside_details(page, receiving_location, referring_pathologist, referring_site)
    choose(item, "Item kind", name="Block")
    field(item, "Received marking").fill(MARKING)
    choose(page, "Case type", value=str(surgical.pk))
    button(page, "Show fields for case type").press("Enter")
    expect(button(page, "Discard material entries and change case type")).to_be_visible()
    expect(field(item, "Received marking")).to_have_value(MARKING)
    choose(page, "Case type", value=str(consultation_type.pk))
    button(page, "Show fields for case type").press("Enter")

    button(page, "Add received item").press("Enter")
    slide = page.get_by_role("group", name="Received item 2", exact=True)
    expect(field(slide, "Item kind")).to_be_focused()
    choose(slide, "Item kind", name="Slide")
    choose(slide, "Received parent block", name="Item 1")
    button(page, "Review outside receipt").press("Enter")
    expect(
        slide.get_by_text("Enter the marking or confirm that this item has none.")
    ).to_be_visible()
    expect(field(slide, "Received marking")).to_be_focused()
    expect(field(item, "Received marking")).to_have_value(MARKING)
    expect(field(page, "Outside diagnosis as supplied")).to_have_value(DIAGNOSIS)
    field(slide, "No marking was present").check()
    button(page, "Add group").press("Enter")
    group = page.get_by_role("group", name="Group B", exact=True)
    expect(field(group, "Site")).to_be_focused()
    field(group, "Site").fill("Example received material")
    button(page, "Add received item").press("Enter")
    independent = page.get_by_role("group", name="Received item 3", exact=True)
    choose(independent, "Group", name="Group B")
    choose(independent, "Item kind", name="Slide")
    field(independent, "No marking was present").check()
    button(page, "Add received item").press("Enter")
    extra = page.get_by_role("group", name="Received item 4", exact=True)
    expect(field(extra, "Item kind")).to_be_focused()
    expect(native_select(field(extra, "Group"))).to_have_value("")
    button(page, "Review outside receipt").press("Enter")
    expect(extra.get_by_text("This field is required.", exact=True)).to_have_count(2)
    expect(field(extra, "Group")).to_be_focused()
    expect(field(group, "Site")).to_have_value("Example received material")
    expect(field(item, "Received marking")).to_have_value(MARKING)
    expect(field(page, "Outside diagnosis as supplied")).to_have_value(DIAGNOSIS)
    field(extra, "Remove this item").press("Space")
    expect(field(extra, "Remove this item")).to_be_checked()
    button(page, "Review outside receipt").press("Enter")
    expect(extra.get_by_text("This field is required.", exact=True)).to_have_count(0)
    reviewed = page.get_by_role("group", name="Reviewed outside receipt")
    expect(reviewed.get_by_text("Parent block item 1", exact=False)).to_be_visible()
    expect(reviewed.get_by_text("Item 3 · Group B · Slide", exact=False)).to_be_visible()
    expect(reviewed.get_by_text("Item 4", exact=False)).to_have_count(0)
    confirm = reviewed.get_by_role("checkbox")
    expect(confirm).to_be_focused()
    confirm.press("Space")
    if view.phone:
        problems = []
        check(page, "Outside receipt review", problems)
        assert not problems, problems
    button(page, "Accession case").press("Enter")
    expect(page.get_by_role("heading", name="Outside consultation")).to_be_visible()
    assert (
        ReceiptLine.objects.get(sequence=2).slide.block_id
        == ReceiptLine.objects.get(sequence=1).block_id
    )
    page.get_by_role("link", name="Outside source").press("Enter")
    expect(page.get_by_role("heading", name="Original outside diagnosis")).to_be_visible()
    expect(page.get_by_text("Example transcription from outside.", exact=False)).to_be_visible()
    button(page, "Help").press("Enter")
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel.get_by_text("Read the original transcription", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_native_accession_without_inventing_a_container(
    staff_page,
    consultation_type,
    receiving_location,
    referring_lab,
    referring_pathologist,
    referring_site,
    patient,
):
    page = staff_page
    page.get_by_role("link", name="Choose a referring laboratory").press("Enter")
    choose(page, "Referring laboratory", value=str(referring_lab.pk), native=True)
    button(page, "Continue").press("Enter")
    find_patient(page, patient)
    choose(page, "Case type", value=str(consultation_type.pk), native=True)
    button(page, "Show fields for case type").press("Enter")
    outside_details(page, receiving_location, referring_pathologist, referring_site, native=True)
    item = page.get_by_role("group", name="Received item 1", exact=True)
    choose(item, "Item kind", name="Slide", native=True)
    field(item, "No marking was present").check()
    button(page, "Add received item").press("Enter")
    extra = page.get_by_role("group", name="Received item 2", exact=True)
    button(page, "Review outside receipt").press("Enter")
    expect(extra.get_by_text("This field is required.", exact=True)).to_be_visible()
    expect(field(extra, "Item kind")).to_be_focused()
    field(extra, "Remove this item").press("Space")
    button(page, "Review outside receipt").press("Enter")
    reviewed = page.get_by_role("group", name="Reviewed outside receipt")
    expect(reviewed.get_by_text("No marking", exact=False)).to_be_visible()
    reviewed.get_by_role("checkbox").check()
    button(page, "Accession case").press("Enter")
    expect(page.get_by_role("heading", name="Outside consultation")).to_be_visible()
    line = ReceiptLine.objects.get()
    assert line.slide.block_id is None and line.part.containers is None
    assert SourceRevision.objects.get().diagnosis == DIAGNOSIS.replace("\n", "\r\n")
    page.get_by_role("link", name=line.label, exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Received item", level=1)).to_be_visible()
    expect(page.get_by_text("No marking", exact=True)).to_be_visible()
