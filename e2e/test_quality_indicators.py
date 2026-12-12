"""A supervisor follows live work and the records behind each monthly figure."""

import re

import pytest
from conftest import NARROW, Lab, View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import check, open_review, switch_to
from test_panel_spacing import CHECK
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def open_quality(page, view):
    if view.phone:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
        page.locator("#vr-nav.show").wait_for()
    link = page.locator("#vr-nav").get_by_role("link", name="Quality indicators")
    link.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1, name="Quality indicators")).to_be_visible()


def fits(page, view):
    problems = []
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": view.viewport["height"]})
        check(page, page.title(), problems)
        assert not page.locator("main .vr-table-wrap").evaluate_all(
            "tables => tables.some(el => el.scrollWidth > el.clientWidth + 1)"
        ), (page.title(), width)
    page.set_viewport_size(view.viewport)
    problems.extend(page.evaluate(CHECK)["problems"])
    assert not problems and not page.console_errors


def test_supervisor_follows_live_stage_and_monthly_counts(page: Page, demo: Lab, view: View):
    sign_in(page, "demo_supervisor", demo.password)
    delayed = page.get_by_role("link", name="1 delayed case · In histology")
    expect(delayed).to_be_visible()
    fits(page, view)
    delayed.click()
    expect(page.get_by_role("heading", level=1, name="Delayed cases")).to_be_visible()
    expect(page.locator("main .vr-row-link")).to_have_count(1)
    expect(page.locator("main")).to_contain_text("Received before")
    fits(page, view)
    page.get_by_role("link", name="Work in progress by stage").click()
    open_quality(page, view)
    expect(page.locator("main")).to_contain_text("20 calendar days (demonstration value)")
    fits(page, view)
    for section, path in (
        ("First reports signed", "signed/all"),
        ("Open cases", "open/delayed"),
        ("Requisition deficiencies", "deficiencies/reason"),
        ("Requisition deficiencies", "deficiencies/receipts"),
        ("Slides rejected", "slides/rejected"),
        ("Slides rejected", "slides/all"),
    ):
        table = page.get_by_role("table", name=section, exact=True)
        link = table.locator(f'a[href*="/{path}/"]').first
        expect(link).to_be_visible()
        count = int(link.inner_text().replace(",", ""))
        link.focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(re.compile(f"/{path}/"))
        if count:
            expect(page.locator("main .vr-row-link")).to_have_count(count)
            expect(page.locator(".vr-pagination p.vr-count")).to_contain_text(f"of {count}")
            expect(page.locator("main .vr-row-link").first).to_have_attribute(
                "href", re.compile(r"^/cases/\d+/")
            )
        else:
            expect(page.get_by_text("No records in this count")).to_be_visible()
        fits(page, view)
        page.locator("main").get_by_role("link", name="Quality indicators", exact=True).click()
        expect(page.get_by_role("heading", level=1, name="Quality indicators")).to_be_visible()


def test_admin_finds_quality_and_changes_the_delay_limit(page: Page, demo: Lab, view: View):
    sign_in(page, "demo_admin", demo.password)
    open_quality(page, view)
    expect(page.get_by_role("table", name="First reports signed")).to_be_visible()
    page.goto("/lab/profile/")
    page.get_by_role("link", name="Edit case delay limit").click()
    dialog = page.get_by_role("dialog")
    days = field(dialog, "Days before a case counts as delayed")
    expect(days).to_have_value("20")
    days.fill("0")
    reason = field(dialog, "Reason")
    reason.fill("Synthetic change for the month.")
    dialog.get_by_role("button", name="Save changes").click()
    expect(dialog).to_contain_text("Choose from 1 to 32767 days")
    expect(days).to_be_focused()
    expect(reason).to_have_value("Synthetic change for the month.")
    days.fill("")
    dialog.get_by_role("button", name="Save changes").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Case delay limit cleared")
    open_quality(page, view)
    expect(page.get_by_role("table")).to_have_count(3)
    expect(page.get_by_role("table", name="Open cases")).to_have_count(0)
    expect(page.get_by_role("table", name="Amended reports")).to_be_visible()
    fits(page, view)


def test_long_reason_wraps_on_the_phone_and_keeps_its_original_wording(page: Page, demo: Lab):
    from accounts.models import User
    from catalog.services import update_reason
    from requisitions.models import DeficiencyReason

    reason = DeficiencyReason.objects.get(code="LABEL_MISMATCH")
    name = "W" * 120
    update_reason(
        actor=User.objects.get(username="demo_supervisor"),
        reason_id=reason.pk,
        expected_revision=reason.revision,
        name=name,
        is_active=True,
        reason="Test the longest allowed wording.",
    )
    view = View(NARROW, "light")
    page.set_viewport_size(view.viewport)
    sign_in(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    table = page.get_by_role("table", name="Requisition deficiencies")
    row = table.locator("tbody tr").filter(has_text=name)
    expect(row).to_have_count(1)
    fits(page, view)
    row.locator('a[href*="deficiencies/reason"]').click()
    expect(page.get_by_role("heading", level=1, name="Deficiencies by reason")).to_be_visible()
    expect(page.locator("main .vr-page-meta")).to_contain_text(f"{reason.code} · {name}")
    expect(page.locator("main tbody")).to_contain_text(reason.name)
    fits(page, view)


def test_visitor_can_follow_a_first_sign_out_after_a_fresh_seed(page: Page, demo: Lab):
    from cases.seed import demo_cases

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    sign_in(page, "demo_pathologist", demo.password)
    page.locator("#vr-nav").get_by_role("link", name="Worklist", exact=True).click()
    ready = (
        page.get_by_role("table", name="Worklist")
        .locator("tbody tr")
        .filter(has_text="Ready for review")
    )
    expect(ready).to_have_count(1)
    case_link = ready.locator(".vr-row-link")
    expect(case_link).to_have_text(case.number)
    case_link.click()
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    switch_to(page, "demo_supervisor", demo.password)
    page.locator("#vr-nav").get_by_role("link", name="Quality indicators").click()
    signed = page.locator('main a[href*="/signed/all/"]').filter(has_text="1")
    expect(signed).to_have_count(1)
    signed.click()
    row = page.locator("main .vr-row-link")
    expect(row).to_have_text(case.number)
    expect(row).to_have_attribute("href", f"/cases/{case.pk}/")
    expect(page.locator("main")).to_contain_text("First signed")
    assert not page.console_errors


def test_supervisor_follows_exact_versions_behind_monthly_amendments(
    page: Page, demo: Lab, view: View
):
    from accounts.models import User
    from cases.seed import demo_cases
    from catalog.services import update_amendment_category
    from reports.models import AmendmentCategory, ReportVersion
    from reports.tests.amendments import amendment

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    assert not ReportVersion.objects.exists()
    sign_in(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    table = page.get_by_role("table", name="Amended reports", exact=True)
    current = table.locator("tbody tr").first
    expect(current.get_by_text("Unavailable", exact=True)).to_be_visible()
    current.get_by_role("link", name=re.compile("^0 amended reports signed in ")).press("Enter")
    expect(page.get_by_text("No records in this count")).to_be_visible()

    switch_to(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    expect(
        page.get_by_role("heading", level=1, name=f"{case.number}-R1", exact=True)
    ).to_be_visible()
    original = ReportVersion.objects.get(report__case_id=case.pk, sequence=1)
    category = AmendmentCategory.objects.get(code="DEMO-CARE-DETAIL")
    original_name = category.name
    pathologist = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    first = amendment(
        pathologist,
        case,
        original,
        category=category,
        password=demo.password,
        values=(("site:A", "Synthetic site one"),),
    )
    name = "W" * 120
    category = update_amendment_category(
        actor=supervisor,
        category_id=category.pk,
        expected_revision=category.revision,
        name=name,
        reason="Test the longest allowed wording.",
    )
    second = amendment(
        pathologist,
        case,
        first,
        category=category,
        password=demo.password,
        values=(("site:A", "Synthetic site two"),),
    )
    update_amendment_category(
        actor=supervisor,
        category_id=category.pk,
        expected_revision=category.revision,
        is_active=False,
        reason="Retire the example category.",
    )

    switch_to(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    expect(current).to_contain_text(name)
    expect(current.get_by_text("2000.0", exact=True)).to_be_visible()
    fits(page, view)
    help_button = page.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(
        help_panel.get_by_role("heading", name="Review the reasons for amendments")
    ).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_button).to_be_focused()

    for label, title, versions in (
        (r"^2 amended reports signed in ", "Amended reports", (second, first)),
        (
            rf"^2 amended reports for {category.code} in ",
            "Amended reports by reason",
            (second, first),
        ),
        (r"^1 first report signed in ", "First reports for amendment rates", (original,)),
    ):
        current.get_by_role("link", name=re.compile(label)).press("Enter")
        expect(page.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
        rows = page.locator("main .vr-row-link")
        expect(rows).to_have_text([version.number for version in versions])
        for index, version in enumerate(versions):
            expect(rows.nth(index)).to_have_attribute(
                "href", reverse("reports:version", kwargs={"number": version.number})
            )
        if title == "Amended reports by reason":
            expect(page.locator("main .vr-page-meta")).to_contain_text(name)
            expect(page.locator("main tbody tr").first).to_contain_text(name)
            expect(page.locator("main tbody tr").last).to_contain_text(original_name)
            help_button.press("Enter")
            expect(
                help_panel.get_by_role("heading", name="Quality indicator records")
            ).to_be_visible()
            expect(help_panel.get_by_text("Reason when signed", exact=True).first).to_be_visible()
            page.keyboard.press("Escape")
            expect(help_button).to_be_focused()
        fits(page, view)
        page.locator("main").get_by_role("link", name="Quality indicators", exact=True).click()

    current.get_by_role("link", name=re.compile("^2 amended reports signed in ")).press("Enter")
    page.locator("main .vr-row-link").filter(has_text=first.number).press("Enter")
    expect(page.get_by_role("heading", level=1, name=first.number, exact=True)).to_be_visible()
    assert not page.console_errors
