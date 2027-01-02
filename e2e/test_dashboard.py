"""Each role's dashboard page: its sections, one link from each, and how it behaves in the views."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

WORKLOAD_DUE = "Workload limits due for reassessment"
WAITING_RESCREENS = "Negative cases to rescreen"
CHANGED_RESCREENS = "Rescreens that changed the category"
OPEN_CORRELATIONS = "Correlations and look-back reviews open"

# role -> (the sections, in order, and the figure labels each shows).
PAGES = {
    "pathologist": {
        "Work": [
            "My cases ready for review",
            "My cases in histology",
            "Second reviews asked of me",
            "My second reviews to close",
            "Clinical cases ready to sign",
            "My amendments not signed",
            "Unassigned cases ready for review",
            "My cases waiting for further work",
            "Gynecologic cases to confirm",
            CHANGED_RESCREENS,
            OPEN_CORRELATIONS,
            WORKLOAD_DUE,
            "Cases to gross",
        ],
        "At risk": [
            "Corrected results waiting for an amendment",
            "Specimens in fixative too long",
            "My significant findings without a call",
            "Clinical findings without a call",
        ],
    },
    "pathologists_assistant": {
        "Work": ["Unassigned cases ready for review", "Cases to gross"],
        "At risk": ["Specimens in fixative too long"],
    },
    "histotechnologist": {
        "Work": [
            "Blocks to cut",
            "Cases with slides to stain",
            "Cases with slides to check",
            "Retrieval requests",
            "Overdue loans",
        ],
        "At risk": [
            "Cases with slides to cut again",
            "Slides to stain again after a control",
            "Cases sent back to histology",
        ],
    },
    "supervisor": {
        "Work": [
            "Unassigned cases ready for review",
            "Reportable cases to report",
            WAITING_RESCREENS,
        ],
        "At risk": [
            "Cases sent back to histology",
            "Requisition holds",
            "Significant findings without a call",
            "My slides in the current 24 hours",
            "My days without hours entered",
        ],
        "Performance": [],
    },
    "client_services": {
        "Work": [
            "Cases without a requisition file",
            "Cases without an ordering clinician",
            "Clinicians without an urgent-findings contact",
            "Active organizations without an active contact",
            "Open deficiencies",
            "Report versions not delivered",
        ],
        "At risk": [
            "Oral requests past the laboratory's limit",
            "Amended reports without a client notice",
            "Portal orders past the laboratory's limit",
            "Reports not opened past the laboratory's limit",
            "Send-out reports past the laboratory's limit",
        ],
    },
    "billing": {
        "Work": [
            "Cases without a bill-to party",
            "Charge lines to review",
            "Ready lines not exported",
        ],
        "At risk": ["Signed-out cases without a charge line"],
    },
}
# role -> section -> the tables (figure captions) the section shows besides its links.
TABLES = {
    "histotechnologist": {"Work": ["Further work to cut and stain"]},
    "supervisor": {
        "Work": ["Work in progress by stage"],
        "Performance": ["Turnaround within target", "Slides rejected"],
    },
}
RECENT_ORGANIZATIONS = ("client_services",)  # the roles whose page shows the recent panel
ADMIN_AT_RISK = [
    # Administrators can record their own workload through their operational roles.
    "My days without hours entered",
    "Scheduled jobs needing attention",
    "Email notices needing attention",
    "Outbound messages that failed",
    "Accounts without a required second factor",
    "Laboratory certificates to renew",
]
STATUS = re.compile(r"^(Waiting|Needs attention|Overdue|None waiting)\b")


def patient_names() -> list[str]:
    from patients.seed import DEMO_PATIENTS

    names = []
    for entry in DEMO_PATIENTS:
        details = entry[0]
        if isinstance(details, dict) and "family_name" in details:
            names.append(details["family_name"])
            names.extend(details.get("given_names", "").split())
    return names


def section(page: Page, name: str):
    return page.get_by_role("region", name=name, exact=True)


def figure_count(row) -> int:
    text = row.locator(".vr-queue-count").inner_text()
    return int(re.match(r"[\d,]+", text.strip()).group().replace(",", ""))


def list_total(page: Page) -> int:
    """The total the opened list reports: the pagination footer's, else its empty state's zero."""
    footer = page.locator(".vr-pagination .vr-count").first
    empty = page.locator(".vr-empty").first
    expect(footer.or_(empty)).to_be_visible()
    if footer.count() and footer.is_visible():
        match = re.search(r"of\s+([\d,]+)", footer.inner_text())
        return int(match.group(1).replace(",", ""))
    return 0


@pytest.mark.parametrize("role", list(PAGES))
def test_each_role_page_and_one_link_from_each_section(page: Page, demo, role):
    sign_in(page, f"demo_{role}", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    recent = page.get_by_role("region", name="Recently added organizations")
    if role in RECENT_ORGANIZATIONS:
        expect(recent).to_be_visible()
    else:
        expect(recent).to_have_count(0)
    expected = PAGES[role]
    tables = TABLES.get(role, {})
    if not expected:
        expect(page.get_by_text("This page counts no work for the")).to_be_visible()
        expect(page.locator(".vr-queue-link")).to_have_count(0)
    for name, labels in expected.items():
        region = section(page, name)
        expect(region).to_be_visible()
        for label in labels:
            expect(region.locator(".vr-queue-link strong", has_text=label).first).to_be_visible()
        expect(region.locator(".vr-queue-link")).to_have_count(len(labels))
        for caption in tables.get(name, []):
            expect(region.get_by_role("heading", level=4, name=caption, exact=True)).to_be_visible()
            expect(region.get_by_role("table", name=caption, exact=True)).to_have_count(1)
        expect(region.locator("table")).to_have_count(len(tables.get(name, [])))
    # No patient name or birth date on the page; the Slides rejected period names its last day.
    text = page.locator("main").inner_text()
    for name in patient_names():
        assert name not in text, f"{name} shown on the {role} dashboard"
    dated = re.sub(r"\d+ days to \d{4}-\d\d-\d\d", "", page.locator(".vr-dashboard").inner_text())
    assert not re.search(r"\b(19|20)\d\d-\d\d-\d\d\b", dated)

    workload_due = page.get_by_role("link", name=WORKLOAD_DUE)
    if role != "pathologist":
        expect(workload_due).to_have_count(0)

    dashboard_url = page.url
    for name in expected:
        if not section(page, name).locator(".vr-queue-link").count():
            continue  # a section of tables only: its links are followed below
        row = section(page, name).locator(".vr-queue-link").first
        count = figure_count(row)
        label = row.locator("strong").inner_text()
        row.click()
        expect(page).not_to_have_url(dashboard_url)
        expect(page.get_by_role("heading", level=1).first).to_be_visible()
        assert list_total(page) == count, f"{label}: the list does not match the figure"
        page.go_back()
        expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()

    if role == "pathologist":
        workload = reverse("cytology:workload-limits")
        expect(workload_due).to_have_attribute("href", f"{workload}?due=yes")
        expect(workload_due).to_contain_text("Limit 6 calendar months (demonstration)")
        assert figure_count(workload_due) == 0
        workload_due.press("Enter")
        expect(page).to_have_url(re.compile(r"/workload/limits/\?due=yes$"))
        expect(page.get_by_role("heading", level=1, name="Workload limits")).to_be_visible()
        expect(page.get_by_role("link", name="Due for reassessment (0)")).to_have_attribute(
            "aria-current", "page"
        )
        expect(page.get_by_text("No matching screeners")).to_be_visible()

        page.get_by_role("link", name="Unassessed (1)").press("Enter")
        expect(page).to_have_url(re.compile(r"/workload/limits/\?unassessed=yes$"))
        active_screeners = page.get_by_role("table", name="Active screeners")
        expect(active_screeners.get_by_role("rowheader")).to_have_text("Demo Administrator")
        expect(active_screeners.get_by_role("cell", name="Not assessed")).to_be_visible()


def test_supervisor_follows_a_stage_row_and_the_rejected_slides_period(page: Page, demo):
    sign_in(page, "demo_supervisor", demo.password)
    dashboard_url = page.url
    stages = section(page, "Work").locator("[data-figure=work_by_stage] tbody tr")
    assert stages.count() >= 1
    for row in stages.all():
        expect(row.locator("th a")).to_have_attribute("href", re.compile(r"[?&]status=\w+"))
    # The stage with most cases (the first when none has any).
    counts = [int(row.locator("td").first.inner_text().replace(",", "")) for row in stages.all()]
    row = stages.nth(counts.index(max(counts)))
    label = row.locator("th a").inner_text()
    row.locator("th a").click()
    expect(page).to_have_url(re.compile(r"status="))
    expect(page.get_by_role("heading", level=1).first).to_be_visible()
    assert list_total(page) == max(counts), f"{label}: the list does not match the row"
    page.go_back()
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()

    rate = section(page, "Performance").locator("[data-figure=slides_rejected]")
    current = rate.locator("tbody tr").first
    expect(current.locator("th a")).to_have_text(re.compile(r"^28 days to \d{4}-\d\d-\d\d$"))
    expect(rate.locator("tbody tr").nth(1).locator("th")).to_contain_text("28 days to")
    rejected = int(current.locator("td").nth(1).inner_text().replace(",", ""))
    current.locator("th a").click()
    expect(page).to_have_url(re.compile(r"/histology/rejected/\?"))
    expect(page.get_by_role("heading", level=1, name="Rejected slides")).to_be_visible()
    assert list_total(page) == rejected, "Slides rejected: the list does not match the row"
    assert page.url != dashboard_url


def test_histotechnologist_figures_from_the_seed(page: Page, demo):
    sign_in(page, "demo_histotechnologist", demo.password)
    cut_again = page.locator("[data-figure=slides_to_cut_again]")
    sent_back = page.locator("[data-figure=sent_back]")
    assert figure_count(cut_again) == 1
    assert figure_count(sent_back) == 0
    expect(sent_back).to_contain_text("None waiting")
    # The demonstration's one retrieval request; no loan is out.
    requests = page.locator("[data-figure=retrieval_requests]")
    assert figure_count(requests) == 1
    expect(requests).to_contain_text("1 demonstration record")
    assert figure_count(page.locator("[data-figure=overdue_loans]")) == 0


def test_histotechnologist_page_in_every_view(page: Page, demo, view: View):
    sign_in(page, "demo_histotechnologist", demo.password)
    rows = page.locator(".vr-queue-link")
    expect(rows).to_have_count(8)
    for row in rows.all():
        assert row.bounding_box()["height"] >= 44
        expect(row.locator(".vr-queue-copy small")).to_have_text(STATUS)
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    expect(page.get_by_role("region", name="Recently added organizations")).to_have_count(0)

    button = page.get_by_role("button", name="Queue definitions")
    button.click()
    sheet = page.get_by_role("dialog", name="Queue definitions")
    expect(sheet).to_be_visible()
    expect(sheet).to_be_focused()
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(button).to_be_focused()


def test_client_services_page_in_every_view(page: Page, demo, view: View):
    sign_in(page, "demo_client_services", demo.password)
    rows = page.locator(".vr-queue-link")
    expect(rows).to_have_count(11)
    for row in rows.all():
        assert row.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    work = section(page, "Work").bounding_box()
    recent = page.get_by_role("region", name="Recently added organizations")
    expect(recent).to_be_visible()
    recent = recent.bounding_box()
    if view.phone:
        assert recent["y"] >= work["y"] + work["height"] - 1
    else:
        assert recent["x"] >= work["x"] + work["width"] - 1


def test_administrator_at_risk_figures_and_one_link(page: Page, demo):
    password = "Admin-role-" + demo.password
    make_user("e2e_admin", password, "admin")
    sign_in(page, "e2e_admin", password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    expect(page.locator(".vr-dashboard")).to_have_attribute("data-role", "admin")
    expect(page.get_by_role("link", name=WORKLOAD_DUE)).to_have_count(0)
    expect(page.get_by_role("region", name="Recently added organizations")).to_have_count(0)
    at_risk = section(page, "At risk")
    expect(at_risk).to_be_visible()
    for label in ADMIN_AT_RISK:
        figure = at_risk.locator(".vr-queue-link", has=page.locator("strong", has_text=label))
        expect(figure).to_have_count(1)
        assert figure_count(figure) >= 0
    expect(at_risk.locator(".vr-queue-link")).to_have_count(len(ADMIN_AT_RISK))

    dashboard_url = page.url
    at_risk.locator(".vr-queue-link", has_text="Scheduled jobs needing attention").click()
    expect(page).not_to_have_url(dashboard_url)
    expect(page).to_have_url(re.compile(r"/scheduled-jobs/"))
    expect(page.get_by_role("heading", level=1, name="Scheduled jobs")).to_be_visible()


def test_a_person_with_two_roles_switches_pages_by_keyboard(page: Page, demo):
    password = "Two-roles-" + demo.password
    make_user("e2e_two_roles", password, "pathologists_assistant", "histotechnologist")
    sign_in(page, "e2e_two_roles", password)
    expect(page.locator(".vr-dashboard")).to_have_attribute("data-role", "pathologists_assistant")

    menu = page.get_by_role("button", name="Pathologists' assistant", exact=True)
    for _ in range(80):
        page.keyboard.press("Tab")
        if menu.evaluate("el => el === document.activeElement"):
            break
    else:
        pytest.fail("The role menu button is not reachable with Tab")
    page.keyboard.press("Enter")
    expect(menu).to_have_attribute("aria-expanded", "true")
    target = page.locator(".dropdown-menu.show").get_by_role("link", name="Histotechnologist")
    for _ in range(4):
        page.keyboard.press("ArrowDown")
        if target.evaluate("el => el === document.activeElement"):
            break
    expect(target).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".vr-dashboard")).to_have_attribute("data-role", "histotechnologist")
    expect(page.get_by_role("button", name="Histotechnologist", exact=True)).to_be_visible()
    expect(section(page, "Work").get_by_text("Blocks to cut")).to_be_visible()

    page.goto("/")
    expect(page.locator(".vr-dashboard")).to_have_attribute("data-role", "histotechnologist")
    page.goto("/?role=supervisor")  # not held: a page of a held role
    expect(page.locator(".vr-dashboard")).to_have_attribute(
        "data-role", re.compile("^(pathologists_assistant|histotechnologist)$")
    )


def test_grossing_filter_matches_specimens_in_fixative_too_long(page: Page, demo):
    sign_in(page, "demo_pathologists_assistant", demo.password)
    figure = page.locator("[data-figure=fixative_too_long]")
    count = figure_count(figure)
    assert count >= 1
    page.goto("/")
    page.get_by_role("link", name=re.compile("Cases to gross")).click()
    expect(page.get_by_role("heading", level=1).first).to_be_visible()
    expect(page.get_by_role("combobox", name="Time in fixative")).to_be_visible()
    pick(field(page, "Time in fixative"), value="over")  # its label names the limit
    page.get_by_role("button", name="Apply").click()
    expect(page).to_have_url(re.compile(r"fixative=over"))
    assert list_total(page) == count


def test_unassigned_ready_for_review_from_the_seed(page: Page, demo):
    """The histology seed leaves one case ready for review that nobody is assigned: the figure is
    not empty on the demonstration, and it opens the unassigned list with the same count."""
    sign_in(page, "demo_pathologists_assistant", demo.password)
    row = page.locator("[data-figure=unassigned_ready_for_review]")
    count = figure_count(row)
    assert count >= 1
    row.click()
    expect(page).to_have_url(re.compile(r"group=ready"))
    assert list_total(page) == count


def test_further_work_figures_link_to_the_same_demonstration_case(page, demo):
    from cases.seed import demo_cases

    case = demo_cases(["DEMO-REQ-017"])["DEMO-REQ-017"]
    sign_in(page, "demo_pathologist", demo.password)
    waiting = page.locator("[data-figure=my_waiting_for_further_work]")
    assert figure_count(waiting) == 1
    waiting.press("Enter")
    assert list_total(page) == 1
    expect(page.get_by_role("link", name=case.number, exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    bench = section(page, "Work").get_by_role("table", name="Further work to cut and stain")
    levels = bench.get_by_role("link", name="Levels and recuts", exact=True)
    assert bench.get_by_role("row").nth(1).locator("td").first.inner_text() == "1"
    levels.press("Enter")
    assert list_total(page) == 1
    expect(page.get_by_role("link", name=f"{case.number}-FWORK-2", exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    stage = section(page, "Work").get_by_role("table", name="Work in progress by stage")
    further = stage.get_by_role("link", name="Further work", exact=True)
    row = stage.get_by_role("row").filter(
        has=page.get_by_role("link", name="Further work", exact=True)
    )
    assert row.locator("td").first.inner_text() == "1"
    further.press("Enter")
    assert list_total(page) == 1
    expect(page.get_by_role("link", name=case.number, exact=True)).to_be_visible()
