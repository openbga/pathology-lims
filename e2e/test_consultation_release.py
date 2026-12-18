"""A consultation from an outside slide through local review and the signed PDF."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_diagnosis import editor
from test_documentation import open_help
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import download
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

from cases.tests.conftest import *  # noqa: F403 - ordinary accession data and roles
from cases.tests.conftest import PASSWORD
from consultations.services import correct_source
from consultations.tests.arrivals import MARKING, REFERENCE
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site
from consultations.tests.test_corrections import source_details
from histology.tests.helpers import accession_case
from reports.models import ReportFile, ReportVersion
from reports.tests.amendments import category_for_test
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import viewer_signer as viewer_signer
from reports.tests.consultations import diagnose
from signout.services import assign_case

pytestmark = pytest.mark.django_db(transaction=True)
LOCAL = "Example local interpretation."
CORRECTED = "Another outside example."
ORIGINAL = "Example outside wording"
STAFF = "Outside diagnosis for staff review"
REPORT = "Consultation on outside material"


def test_keyboard_review_and_signed_consultation(
    page, view, lab, viewer_signer, accessioner, supervisor, consultation_args
):
    case = accession_case(actor=accessioner, **consultation_args())
    assign_case(actor=supervisor, case_id=case.pk, pathologist=viewer_signer.pk, seen=None)
    sign_in(page, viewer_signer.username, PASSWORD)
    page.goto(reverse("signout:case", args=[case.pk]))
    main = page.get_by_role("main")
    staff = main.get_by_role("region", name=STAFF)
    source = staff.get_by_role("link", name="Outside source")
    receipt = staff.get_by_role("link", name=f"{case.number}-A-1")
    expect(staff).to_contain_text(ORIGINAL)
    expect(staff).not_to_contain_text(MARKING.strip())
    expect(main).not_to_contain_text("Not grossed yet")
    add = header(page).get_by_role("link", name="Add a diagnosis", exact=True)
    check_layout(page, view, "Consultation review", primary=add, links=[source, receipt])
    assert_focus_ring(source)
    source.press("Enter")
    expect(main.get_by_role("heading", name="Original outside diagnosis")).to_be_visible()
    page.goto(reverse("signout:case", args=[case.pk]))
    add.press("Enter")
    form = editor(page, f"Add a diagnosis to {case.number}")
    content = form.locator("#vr-form-content")
    expect(content).to_have_attribute("aria-busy", "false")
    expect(form.get_by_role("region", name=STAFF)).to_contain_text(ORIGINAL)
    diagnosis = field(form, "Diagnosis")
    expect(diagnosis).to_have_value("")
    part = form.get_by_role("checkbox", name="Part A")
    expect(part).to_be_enabled()
    part.press("Space")
    expect(part).to_be_checked()
    diagnosis.fill(LOCAL)
    save = form.get_by_role("button", name="Save the diagnosis", exact=True)
    correct_source(**source_details(accessioner, case))
    save.press("Enter")
    expect(form).to_contain_text("The consultation changed")
    expect(form).to_contain_text(CORRECTED)
    expect(content).to_have_attribute("aria-busy", "false")
    expect(part).to_be_checked()
    expect(diagnosis).to_have_value(LOCAL)
    save.press("Enter")
    expect(main.get_by_role("region", name="Diagnosis", exact=True)).to_contain_text(LOCAL)
    header(page).get_by_role("link", name="Sign out", exact=True).press("Enter")
    expect(staff).to_contain_text(CORRECTED)
    printed = main.get_by_role("region", name=REPORT)
    expect(printed).to_contain_text(REFERENCE)
    expect(printed).to_contain_text(f"{case.number}-A-1")
    expect(printed).not_to_contain_text(CORRECTED)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(main.locator("[data-vr-kept]")).to_have_count(0)
    password = field(page, "Your password")
    submit = sign_button(page)
    check_layout(page, view, "Consultation sign-out", primary=submit)
    submit.press("Enter")
    expect(password).to_be_focused()
    password.fill(PASSWORD)
    password.press("Tab")
    expect(main.get_by_role("link", name="Cancel", exact=True)).to_be_focused()
    page.keyboard.press("Tab")
    expect(submit).to_be_focused()
    page.keyboard.press("Enter")
    number = f"{case.number}-R1"
    expect(main.get_by_role("heading", level=1, name=number)).to_be_visible()
    expect(printed).to_contain_text(REFERENCE)
    expect(main).to_contain_text(LOCAL)
    expect(staff).to_have_count(0)
    for text in (CORRECTED, ORIGINAL, MARKING.strip(), "Gross description"):
        expect(main).not_to_contain_text(text)
    action = header(page).get_by_role("link", name="Download PDF")
    check_layout(page, view, "Signed consultation", primary=action)
    assert_focus_ring(action)
    with page.expect_download() as event:
        action.press("Enter")
    version = ReportVersion.objects.get(number=number)
    assert event.value.path().read_bytes() == bytes(
        ReportFile.objects.with_pdf().get(version=version).pdf
    )
    assert not page.console_errors


@pytest.mark.confirmation
def test_clear_an_outside_consultation_site(
    page, view, lab, viewer_signer, accessioner, supervisor, consultation_args
):
    site = "Example source"
    case = accession_case(actor=accessioner, **consultation_args(parts=[{"site_text": site}]))
    diagnose(case, viewer_signer, supervisor)
    first = ReportVersion.objects.get(pk=sign(viewer_signer, case).pk)
    category = category_for_test()
    sign_in(page, viewer_signer.username, PASSWORD)
    page.goto(reverse("reports:version", args=[first.number]))
    actions = header(page)
    main = page.get_by_role("main")
    heading = main.get_by_role("region", name="Diagnosis", exact=True).get_by_role(
        "heading", level=3
    )
    expect(heading).to_have_text(f"Part A · {site}")
    actions.get_by_role("link", name="Amend report").press("Enter")
    pick(field(page, "Category"), label=f"{category.name} ({category.code})")
    field(page, "Reason").fill("Remove a site entered in error.")
    actions.get_by_role("button", name="Open amendment").press("Enter")
    clear = main.get_by_role("checkbox", name="Clear site (A)")
    expect(clear).to_be_visible()
    save = actions.get_by_role("button", name="Save changes")
    check_layout(page, view, "Consultation site correction", primary=save)
    open_help(page)
    expect(page.locator("#vr-documentation")).to_contain_text("Part sites")
    page.get_by_role("button", name="Close documentation").press("Enter")
    clear.press("Space")
    save.press("Enter")
    review = actions.get_by_role("button", name="Review amendment")
    expect(review).to_be_visible()
    expect(clear).to_be_checked()
    review.press("Enter")
    proposed = main.get_by_role("region", name="Review amendment")
    expect(proposed).to_contain_text("Site (A)")
    expect(proposed).to_contain_text("Cleared")
    password = field(page, "Your password")
    submit = actions.get_by_role("button", name="Sign amendment")
    password.fill("incorrect-example-password")
    submit.press("Enter")
    expect(password).to_be_focused()
    expect(password).to_have_value("")
    assert ReportVersion.objects.filter(report__case=case).count() == 1
    password.fill(PASSWORD)
    submit.press("Enter")
    expect(main.get_by_role("heading", level=1, name=f"{case.number}-R2")).to_be_visible()
    expect(heading).to_have_text("Part A")
    expect(main.get_by_role("region", name=REPORT)).to_contain_text(REFERENCE)
    download(page, actions, ReportVersion.objects.get(replaces=first))
    main.get_by_role("region", name="Report version", exact=True).get_by_role(
        "link", name=first.number, exact=True
    ).press("Enter")
    expect(heading).to_have_text(f"Part A · {site}")
    download(page, actions, first)
    assert not page.console_errors
