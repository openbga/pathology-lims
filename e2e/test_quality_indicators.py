"""A supervisor follows live work and the records behind each monthly figure."""

import re

import pytest
from conftest import NARROW, Lab, View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import check, open_review, switch_to
from test_panel_spacing import CHECK
from test_phone_layout import open_filter_sheet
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
        ("Turnaround within target", "turnaround/all"),
        ("Turnaround within target", "turnaround/outside"),
        ("Requisition deficiencies", "deficiencies/reason"),
        ("Requisition deficiencies", "deficiencies/receipts"),
        ("Slides rejected", "slides/rejected"),
        ("Slides rejected", "slides/all"),
        ("Significant findings communicated", "findings/all"),
        ("Significant findings communicated", "findings/communicated"),
        ("Significant findings communicated", "findings/outstanding"),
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
    expect(page.get_by_role("table")).to_have_count(7)
    expect(page.get_by_role("table", name="Open cases")).to_have_count(0)
    expect(page.get_by_role("table", name="Amended reports")).to_be_visible()
    expect(page.get_by_role("table", name="Significant findings communicated")).to_be_visible()
    expect(page.get_by_role("table", name="Second review agreement")).to_be_visible()
    fits(page, view)


def test_supervisor_checks_the_flags_behind_recorded_calls(page: Page, demo: Lab, view: View):
    from accounts.models import User
    from cases.seed import demo_cases
    from reports import call_selectors, calls
    from reports.tests.test_call_history import raising, recording

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    pathologist = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    participant = call_selectors.available_contacts(supervisor, case.pk).first()
    sign_in(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    title = "Significant findings communicated"
    table = page.get_by_role("table", name=title, exact=True)
    current = table.locator("tbody tr").first
    before = [int(link.inner_text()) for link in current.get_by_role("link").all()]
    oldest = table.locator("tbody tr").last
    expect(oldest.get_by_text("Unavailable", exact=True)).to_be_visible()
    oldest.get_by_role("link", name=re.compile("^0 flags raised in ")).press("Enter")
    expect(page.get_by_text("No records in this count")).to_be_visible()
    fits(page, view)

    answer = calls.raise_finding(**raising(pathologist, case))
    pending = calls.raise_finding(**raising(pathologist, case, "Separate synthetic finding."))
    call = calls.record_call(**recording(supervisor, case, participant, flag=answer))
    back = page.locator("main").get_by_role("link", name="Quality indicators", exact=True)
    back.press("Enter")
    expect(current.get_by_role("link")).to_have_text(
        [str(before[0] + 2), str(before[1] + 1), str(before[2] + 1)]
    )
    expect(current.get_by_text("Unavailable", exact=True)).to_have_count(0)
    fits(page, view)
    help_button = page.get_by_role("button", name="Help", exact=True)
    help_panel = page.get_by_role("dialog", name="Page documentation")
    help_button.press("Enter")
    expect(
        help_panel.get_by_role("heading", name="Check calls about significant findings")
    ).to_be_visible()
    help_panel.locator("summary").filter(has_text=title).press("Enter")
    expect(
        help_panel.locator("dt").filter(has_text="Median hours to first recording")
    ).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_button).to_be_focused()

    for cohort, heading, flags in (
        ("all", "Significant findings flagged", [pending, answer]),
        ("communicated", title, [answer]),
        ("outstanding", "Significant findings without a call", [pending]),
    ):
        link = current.locator(f'a[href*="/findings/{cohort}/"]')
        count = int(link.inner_text())
        if view.phone:
            box = link.bounding_box()
            assert min(box["width"], box["height"]) >= 44
        link.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", level=1, name=heading, exact=True)).to_be_visible()
        expect(page.locator("main .vr-page-intro time")).to_have_text(
            re.compile(r"\d\d:\d\d:\d\d\.\d{6} ")
        )
        expect(page.locator("main .vr-row-link")).to_have_count(count)
        rows = page.locator("main tbody tr").filter(has_text=case.number)
        expect(rows).to_have_count(len(flags))
        for index, finding in enumerate(flags):
            row = rows.nth(index)
            expect(row).to_contain_text(f"Finding {finding.sequence}")
            expect(row).to_contain_text("Demonstration")
            expect(row.locator("time")).to_have_count(2 if finding == answer else 1)
            expect(row.locator(".vr-row-link")).to_have_attribute(
                "href", reverse("cases:detail", args=[case.pk])
            )
        for private in (answer.description, pending.description, call.message, participant.name):
            expect(page.locator("main")).not_to_contain_text(private)
        if cohort == "all":
            help_button.press("Enter")
            expect(
                help_panel.get_by_role("heading", name="Identify a flag on a case")
            ).to_be_visible()
            help_panel.locator("summary").filter(has_text="Significant findings flagged").press(
                "Enter"
            )
            expect(help_panel.get_by_text("Flagged", exact=True)).to_be_visible()
            page.keyboard.press("Escape")
            expect(help_button).to_be_focused()
            captured = page.url
            if view.phone:
                open_filter_sheet(page)
            search = page.locator("main").get_by_role("searchbox", name="Search", exact=True)
            search.fill("NO-SUCH-CASE")
            search.press("Enter")
            expect(page.get_by_text("No flags match these filters")).to_be_visible()
            page.get_by_role("link", name="Clear filters").press("Enter")
            expect(page).to_have_url(captured)
            page.goto(captured + "&q=" + "W" * 201)
            expect(page.get_by_text("These filters cannot be applied")).to_be_visible()
            expect(page.locator("main .vr-row-link")).to_have_count(0)
            if view.phone:
                sheet = page.get_by_role("dialog", name="Filter and sort", exact=True)
                expect(search).to_be_focused()
                page.keyboard.press("Escape")
                expect(sheet).to_be_hidden()
                expect(page.get_by_role("button", name="Filter and sort")).to_be_focused()
            fits(page, view)
            page.get_by_role("link", name="Clear filters").press("Enter")
            expect(page).to_have_url(captured)
            expect(rows).to_have_count(2)
        fits(page, view)
        if cohort != "outstanding":
            back.press("Enter")
    rows.locator(".vr-row-link").press("Enter")
    expect(page).to_have_url(re.compile(rf"/cases/{case.pk}/$"))
    assert not page.console_errors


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


def test_supervisor_opens_the_cases_signed_within_target(page: Page, demo: Lab, view: View):
    from cases.seed import demo_cases

    reference = "DEMO-REQ-003"
    case = demo_cases([reference])[reference]
    sign_in(page, "demo_pathologist", demo.password)
    open_review(page, case)
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    expect(
        page.get_by_role("heading", level=1, name=f"{case.number}-R1", exact=True)
    ).to_be_visible()

    # Received and signed the same day, so within any target counted in working days.
    switch_to(page, "demo_supervisor", demo.password)
    open_quality(page, view)
    current = page.get_by_role("table", name="Turnaround within target").locator("tbody tr").first
    expect(current.get_by_text("100.0%", exact=True)).to_be_visible()
    current.get_by_role("link", name=re.compile("^1 · Within target · ")).press("Enter")
    expect(
        page.get_by_role("heading", level=1, name="First reports signed within target")
    ).to_be_visible()
    row = page.locator("main table[data-vr-grid] tbody tr")
    expect(row).to_have_count(1)
    expect(row).to_contain_text(case.number)
    expect(row).to_contain_text("2 working days from receipt")
    fits(page, view)

    # The month opens by case type and pathologist, and a row's count opens the same case.
    page.locator("main").get_by_role("link", name="Quality indicators", exact=True).click()
    current.get_by_role("link", name=re.compile("by case type and pathologist$")).press("Enter")
    title = "Turnaround by case type and pathologist"
    expect(page.get_by_role("heading", level=1, name=title)).to_be_visible()
    expect(page.get_by_role("link", name="Next month")).to_have_count(0)
    for table in ("By case type", "By pathologist"):
        rows = page.get_by_role("table", name=table, exact=True).locator("tbody tr, tfoot tr")
        expect(rows).to_have_count(2)
        for index in range(2):
            expect(rows.nth(index).get_by_role("link")).to_have_text(["1", "1", "0", "0"])
            expect(rows.nth(index).get_by_text("100.0%", exact=True)).to_be_visible()
    fits(page, view)
    signer = rows.first.locator("th").inner_text()
    assert "(demo_pathologist)" in signer
    rows.first.get_by_role("link", name=re.compile("^1 · Within target · ")).press("Enter")
    expect(page.locator("main .vr-page-meta")).to_contain_text(f"Pathologist: {signer}")
    expect(page.locator("main .vr-row-link")).to_have_text(case.number)
    fits(page, view)
    page.locator("main").get_by_role("link", name=title, exact=True).press("Enter")

    # The same row shows the time in each stage, and its count opens the case with its own times.
    stages = page.get_by_role("table", name="Time in each stage by pathologist", exact=True)
    row = stages.locator("tbody tr")
    expect(row.get_by_role("link")).to_have_text(["1", "0"])
    expect(row).to_contain_text(re.compile(r"\d+ (d|h|min)"))
    fits(page, view)
    row.get_by_role("link", name=re.compile("^1 · Timed · ")).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("First reports with stage times")
    expect(page.locator("main .vr-page-meta")).to_contain_text(f"Pathologist: {signer}")
    expect(page.locator("main .vr-row-link")).to_have_text(case.number)
    fits(page, view)
    page.locator("main").get_by_role("link", name=title, exact=True).press("Enter")
    expect(page).to_have_url(re.compile("#stages-pathologist$"))
    page.get_by_role("link", name="Previous month").press("Enter")
    expect(page.locator("main .vr-empty-title")).to_have_text(["No first reports signed"] * 4)
    fits(page, view)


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


def test_admin_sets_and_clears_intraoperative_target(page: Page, demo: Lab, view: View):
    from accounts.models import User
    from cases.days import laboratory_date
    from cases.seed import demo_cases
    from intraoperative.tests.factories import receipt, result

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    pathologist = User.objects.get(username="demo_pathologist")
    reported = result(pathologist, receipt(pathologist, case))
    receipt(pathologist, case)
    month = laboratory_date(case.received_at).strftime("%Y-%m")

    sign_in(page, "demo_admin", demo.password)
    open_quality(page, view)
    timing = page.get_by_role("table", name="Intraoperative reporting time")
    outcomes = page.get_by_role("table", name="Intraoperative correlation outcomes")
    expect(timing).to_have_count(0)
    expect(outcomes).to_be_visible()

    def edit_target():
        page.goto(reverse("lab-profile"))
        limits = page.get_by_role("region", name="Time limits")
        trigger = limits.get_by_role("link", name="Edit intraoperative report limit")
        trigger.press("Enter")
        dialog = page.get_by_role("dialog", name="Edit intraoperative report limit")
        expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
        return dialog

    dialog = edit_target()
    minutes = field(dialog, "Minutes for an intraoperative report")
    expect(minutes).to_have_value("")
    expect(minutes).to_be_focused()
    help_button = dialog.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    help_panel = page.get_by_role("dialog", name="Page documentation")
    expect(help_panel.get_by_role("heading", name="Set the reporting target")).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_button).to_be_focused()
    minutes.fill("0")
    reason = field(dialog, "Reason")
    reason.fill("Synthetic report target.")
    save = dialog.get_by_role("button", name="Save changes", exact=True)
    save.press("Enter")
    expect(minutes).to_be_focused()
    expect(reason).to_have_value("Synthetic report target.")
    minutes.fill("10")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    open_quality(page, view)
    expect(page.locator("main")).to_contain_text("10 minutes (demonstration value)")
    expect(timing.locator("tbody tr")).to_have_count(13)
    expect(outcomes.locator("tbody tr")).to_have_count(13)
    fits(page, view)

    within = timing.locator(f'a[href*="/{month}/intraoperative-timing/within/"]')
    expect(within).to_have_text("1")
    expect(within.locator("xpath=../..")).to_contain_text("50.0%")
    within.press("Enter")
    expect(
        page.get_by_role(
            "heading", level=1, name="Intraoperative consultations reported within target"
        )
    ).to_be_visible()
    expect(page.locator("main tbody tr")).to_have_count(1)
    expect(page.locator("main tbody tr")).to_contain_text("Consultation 1 · Part A")
    expect(page.locator("main")).not_to_contain_text(reported.preliminary)
    fits(page, view)
    stale_url = page.url
    page.locator("main").get_by_role("link", name="Quality indicators", exact=True).press("Enter")
    outcomes.locator(f'a[href*="/{month}/intraoperative-outcomes/awaiting-correlation/"]').press(
        "Enter"
    )
    expect(page.locator("main tbody tr")).to_have_count(2)
    expect(page.locator("main tbody tr").filter(has_text="Consultation 2")).to_contain_text("—")
    fits(page, view)

    dialog = edit_target()
    minutes.press("ControlOrMeta+a")
    minutes.press("Backspace")
    reason.fill("Clear the synthetic target.")
    save.press("Enter")
    expect(dialog).to_be_hidden()
    open_quality(page, view)
    expect(timing).to_have_count(0)
    expect(outcomes).to_be_visible()
    assert page.goto(stale_url).status == 409
    expect(page.locator("main")).to_contain_text("List unavailable")
