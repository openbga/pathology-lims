"""A demo pathologist issues a report. The ordering client can download it immediately."""

import re

import pytest
from conftest import View
from helpers import contrast_failures, field, grid_search, pick, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_diagnosis import check, open_review, switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_panel_spacing import CHECK
from test_phone_layout import open_filter_sheet
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def check_layout(page: Page, view: View, title: str):
    problems = []
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        check(page, title, problems)
        assert not page.locator(".vr-table-wrap").evaluate_all(
            "tables => tables.some(el => el.scrollWidth > el.clientWidth + 1)"
        ), (title, width)
    page.set_viewport_size(view.viewport)
    samples = theme_samples(page)
    assert samples["scheme"] == view.theme
    problems.extend(contrast_failures(samples))
    problems.extend(page.evaluate(CHECK)["problems"])
    assert not problems, problems


def check_help(page: Page, entry: str):
    open_help(page)
    assert help_id(page) == entry
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text("Download PDF")
    panel.get_by_role("button", name="Close documentation").click()
    expect(panel).to_be_hidden()


def download(page: Page, row, version):
    from reports.models import ReportFile

    with page.expect_download() as event:
        row.get_by_role("link", name=re.compile(r"^Download PDF")).click()
    saved = event.value
    assert saved.suggested_filename == f"{version.number}.pdf"
    assert saved.path().read_bytes() == bytes(
        ReportFile.objects.with_pdf().get(version=version).pdf
    )


@pytest.mark.confirmation
def test_demo_sign_out_and_portal_report(page: Page, demo, view: View):
    from django.urls import reverse

    from cases.seed import demo_cases
    from core.models import AccessRecord
    from reports.models import ReportVersion
    from signout.seed import DRAFTS

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    patient = case.patient.family_name
    version_number = f"{case.number}-R1"
    case_url = reverse("portal:case", args=[case.pk])
    pdf_url = reverse("portal:download", args=[version_number])
    assert case.client.account_number == "EXDERM"
    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    expect(page.get_by_role("heading", level=1, name=version_number)).to_be_visible()
    version = ReportVersion.objects.get(number=version_number)
    opened = AccessRecord.objects.filter(
        account__username="demo_client",
        capacity="client",
        object_type="reports.reportversion",
        object_id=str(version.pk),
    )
    switch_to(page, "demo_client", demo.password)
    nav = page.get_by_role("navigation", name="Portal")
    cases = nav.get_by_role("link", name="Cases", exact=True)
    cases.press("Enter")
    expect(cases).to_have_attribute("aria-current", "page")
    table = page.get_by_role("table", name="Cases", exact=True)
    row = table.locator("tbody tr").filter(has_text=reference)
    expect(row).to_contain_text(patient)
    expect(row).to_contain_text("Demonstration")
    expect(row).to_contain_text("Signed out")
    expect(page.get_by_role("main")).not_to_contain_text(DRAFTS[reference]["text"])
    check_layout(page, view, "Cases")
    check_help(page, "portal-cases")
    assert not opened.exists()

    if view.phone:
        open_filter_sheet(page)
    search = grid_search(page, "Filter cases")
    expect(search).to_have_attribute("autocomplete", "off")
    search.fill(patient)
    with page.expect_request("**/portal/cases/") as searched:
        search.press("Enter")
    assert searched.value.method == "POST"
    expect(page).to_have_url(re.compile("/portal/cases/$"))
    expect(row).to_contain_text(patient)
    if view.phone:
        open_filter_sheet(page)
    order = page.get_by_role("button", name="Patient name", exact=True)
    assert_focus_ring(order)
    with page.expect_request("**/portal/cases/") as sorted_request:
        order.press("Enter")
    assert sorted_request.value.method == "POST"
    expect(page).to_have_url(re.compile("/portal/cases/$"))
    expect(table.locator('[data-vr-col="patient"]')).to_have_attribute("aria-sort", "ascending")
    expect(row).to_contain_text(patient)
    assert patient not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    assert not opened.exists()

    download(page, row, version)
    assert opened.get().kind == "file"
    row.get_by_role("link", name=case.number, exact=True).press("Enter")
    expect(page).to_have_url(re.compile(f"{case_url}$"))
    expect(cases).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("heading", level=1)).to_have_text(case.number)
    expect(page.get_by_role("main")).not_to_contain_text(DRAFTS[reference]["text"])
    versions = page.get_by_role("table", name="Signed reports", exact=True)
    expect(versions).to_contain_text(version_number)
    expect(versions).to_contain_text("Current")
    expect(versions).to_contain_text(version.signoff.signer_name)
    check_layout(page, view, "Signed report")
    check_help(page, "portal-case")
    assert opened.filter(kind="record").count() == 1
    download(page, versions, version)
    assert opened.filter(kind="file").count() == 2
    page.evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    expect(page.get_by_role("main")).not_to_contain_text(patient)
    expect(page.get_by_role("main")).not_to_contain_text(reference)
    assert page.console_errors == []

    switch_to(page, "demo_client_site", demo.password)
    cases.click()
    expect(page.get_by_role("main")).not_to_contain_text(case.number)
    assert page.goto(case_url).status == 404
    assert page.goto(pdf_url).status == 404


def test_private_search_pages_and_saves_only_the_chosen_size(page: Page, demo):
    from accounts.models import User
    from cases.seed import demo_cases
    from cases.services import accession_case

    original = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    actor = User.objects.get(username="demo_client_services")
    part = original.parts.get()
    for index in range(25):
        accession_case(
            actor=actor,
            patient=original.patient_id,
            client=original.client_id,
            case_type=original.case_type_id,
            priority=original.priority_id,
            collected_on=original.collected_on,
            received_at=original.received_at,
            received_via=original.received_via,
            submitter_reference=f"PORTAL-DEMO-{index:02d}",
            parts=[
                {
                    "site_text": "Example",
                    "procedure": part.procedure_id,
                    "fixative": part.fixative_id,
                }
            ],
        )
    sign_in(page, "demo_client", demo.password)
    page.goto("/portal/cases/")
    search = grid_search(page, "Filter cases")
    query = original.patient.family_name
    search.fill(query)
    search.press("Enter")
    next_page = page.get_by_role("button", name="Next page", exact=True)
    expect(next_page).to_be_visible()
    assert_focus_ring(next_page)
    with page.expect_request("**/portal/cases/") as pager:
        next_page.click()
    assert pager.value.method == "POST"
    expect(page.get_by_text(re.compile("Showing 26–"))).to_be_visible()
    expect(search).to_have_value(query)
    pick(page.get_by_role("combobox", name="Rows per page"), label="50")
    page.get_by_role("button", name="Show", exact=True).click()
    expect(page.get_by_text(re.compile("Showing 1–"))).to_be_visible()
    expect(page).to_have_url(re.compile("/portal/cases/$"))
    expect(search).to_have_value(query)
    page.evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    assert query not in page.content()
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Cases").click()
    expect(search).to_have_value("")
    assert page.locator("#per-page-cases").input_value() == "50"
    assert page.console_errors == []
