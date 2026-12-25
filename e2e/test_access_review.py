"""Trace a demonstration read, open both reports and sign the exact page under review."""

import re

import pytest
from conftest import View
from helpers import contrast_failures, field, pick, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_panel_spacing import CHECK
from test_patients_leaving import HIDE
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)
TEXT = "Checked the service rota and the case list for the demonstration shift."


def test_trace_review_and_sign(page: Page, demo, view: View):
    from access_review.models import Finding
    from accounts.models import User
    from cases.models import Case
    from core.models import AccessRecord
    from patients.merging import merge_evidence, merge_patients
    from patients.models import Patient

    case = Case.objects.get(submitter_reference="DEMO-REQ-003")
    patient = case.patient
    problems = []

    def layout(where):
        if view.phone:
            check(page, where, problems)
        else:
            problems.extend(f"{where}: {issue}" for issue in page.evaluate(CHECK)["problems"])
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not contrast_failures(theme_samples(page))

    def choose_activity(label):
        if view.phone:
            page.get_by_role("button", name=re.compile("^Filter and sort")).click()
        pick(page.locator("#id_source"), label=label)
        page.get_by_role("button", name="Apply", exact=True).click()

    def assert_signed_content_cleared():
        assert not page.evaluate(
            "text => document.documentElement.innerHTML.includes(text)", TEXT
        ), "Signed findings remained in the document"
        expect(main).not_to_contain_text(TEXT)
        expect(main.locator("tbody")).to_have_count(0)
        expect(main).to_contain_text("Hidden after leaving the page.")

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/access-review/")
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", level=1, name="Access review")).to_be_visible()
    layout("activity")
    open_help(page)
    assert help_id(page) == "access-review-activity"
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text("Trace a record")
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    choose_activity("Emergency uses")
    expect(main).to_contain_text("Started emergency access")
    main.locator("tbody details").first.locator("summary").click()
    layout("emergency uses")
    choose_activity("Reads")
    expect(main).to_contain_text(case.number)
    expect(main).not_to_contain_text(patient.family_name)
    main.get_by_role("link", name=re.compile("^demo_supervisor ")).first.click()
    expect(main.get_by_role("heading", level=1)).to_contain_text("Person activity")
    layout("person report")
    main.get_by_role("link", name=patient.number, exact=True).first.click()
    expect(main.get_by_role("heading", level=1)).to_contain_text("Patient activity")
    expect(main).not_to_contain_text(patient.family_name)
    layout("patient report")
    main.get_by_role("button", name=re.compile("Reveal the patient")).click()
    expect(page.locator("#patient-name")).to_contain_text("Reveal recorded.")
    assert patient.family_name in page.locator("#patient-name").inner_text()
    assert AccessRecord.objects.filter(
        account__username="demo_supervisor",
        kind="revealed",
        object_type="patients.patient",
        object_id=str(patient.pk),
    ).exists()
    field(main, "Findings").fill(TEXT)
    page.evaluate(HIDE)
    expect(main).not_to_contain_text(patient.family_name)
    expect(main.locator("tbody, textarea, input[name=evidence]")).to_have_count(0)
    expect(main).to_contain_text("Hidden after leaving the page.")
    page.reload()
    expect(field(main, "Findings")).to_have_value("")
    choose_activity("Reads")
    expect(main).not_to_contain_text(patient.family_name)
    assert "snapshot=" in page.url
    held_count = main.locator("tbody tr").count()
    main.get_by_role("link", name="Latest activity").click()
    assert "snapshot=" not in page.url and "source=read" in page.url
    # Both reopening the patient and applying the filter recorded a read.
    expect(main.locator("tbody tr")).to_have_count(held_count + 2)
    main.get_by_role("link", name="Review and sign").click()
    field(main, "Findings").fill(TEXT)
    main.get_by_role("button", name="Sign findings", exact=True).click()
    expect(main).to_contain_text("Enter your password to sign the findings.")
    expect(field(main, "Findings")).to_have_value(TEXT)
    field(main, "Your password").fill(demo.password)
    main.get_by_role("button", name="Sign findings", exact=True).click()
    expect(main.get_by_role("heading", level=1)).to_contain_text("AR-")
    saved = Finding.objects.get()
    expect(main).to_contain_text(TEXT)
    expect(main).not_to_contain_text(patient.family_name)
    expect(main.locator("tbody tr")).to_have_count(saved.rows)
    page.wait_for_load_state("domcontentloaded")
    layout("signed review")
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    assert_signed_content_cleared()
    main.get_by_role("link", name="Signed findings", exact=True).first.click()
    expect(main.get_by_role("heading", level=1)).to_contain_text("Signed findings")
    expect(main).not_to_contain_text(TEXT)
    layout("signed findings")
    # The server-rendered review can be read while the deferred app script is still loading.
    signed_link = main.get_by_role("link", name=saved.number)
    signed_path = signed_link.get_attribute("href")
    assert signed_path
    pending_app = []

    def hold_app(route):
        pending_app.append(route)

    app_script = "**/static/js/app.js"
    page.route(app_script, hold_app, times=1)
    with page.expect_request(app_script):
        signed_link.click(no_wait_after=True)
    page.wait_for_url(signed_path, wait_until="commit")
    # The form route data is after the main content in the document shell.
    expect(page.locator("#vr-form-routes")).to_be_attached()
    [app_route] = pending_app
    try:
        expect(main).to_contain_text(TEXT)
        expect(main.locator("tbody tr")).to_have_count(saved.rows)
        page.evaluate(HIDE)
        assert_signed_content_cleared()
    finally:
        app_route.continue_()
    page.wait_for_load_state("domcontentloaded")
    assert_signed_content_cleared()

    # A duplicate match was read before the records were merged. Follow the two
    # linked numbers without moving that read to the current patient.
    kept = Patient.objects.get(family_name="Demo-NAKAMURA")
    merged = Patient.objects.get(family_name="Demo-Nakamura")
    actor = User.objects.get(username="demo_supervisor")
    page.goto("/patients/duplicates/")
    expect(main).to_contain_text("Same name and date of birth")
    merge_patients(
        actor=actor,
        kept_id=kept.pk,
        merged_id=merged.pk,
        reason="Confirmed an earlier registration at another demonstration reception.",
        evidence=merge_evidence(actor, kept.pk, merged.pk),
    )
    page.goto(f"/access-review/patients/{merged.pk}/?kind=found")
    expect(main.get_by_role("heading", level=1)).to_contain_text(merged.number)
    expect(main).to_contain_text("Found by an identifier")
    expect(main).not_to_contain_text(merged.family_name)
    linked = main.get_by_role("region", name="Linked patient reports")
    expect(linked).to_contain_text("Record kept")
    layout("linked patient report")
    linked.get_by_role("link", name=re.compile(kept.number)).click()
    expect(main.get_by_role("heading", level=1)).to_contain_text(kept.number)
    expect(linked).to_contain_text(merged.number)
    expect(main).not_to_contain_text(kept.family_name)
    expect(main).not_to_contain_text("DEMO-000609")
    page.evaluate(HIDE)
    expect(linked).to_have_count(0)
    expect(main).not_to_contain_text(merged.number)
    assert not page.console_errors
    assert not problems, "\n".join(problems)
