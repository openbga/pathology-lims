"""Turnaround targets and due dates on the demonstration's synthetic laboratory: a laboratory
supervisor changes a target with a reason and reads it in the history, then opens the overdue and
due-today cases of a stage from the dashboard; a pathologist opens their worklist from a due count
under My cases. Plus the phone sweep of the Turnaround pages and the lists with due dates, in both
themes."""

import re

import pytest
from conftest import View
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_supervisor_changes_a_target_and_opens_the_due_cases_of_a_stage(
    page: Page, demo, view: View
):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/reference-data/turnaround/")
    expect(page.get_by_role("heading", level=1, name="Turnaround targets")).to_be_visible()
    expect(page.get_by_text("Demonstration values", exact=True)).to_be_visible()
    targets = page.get_by_role("region", name="Targets")
    targets.get_by_role("link", name="Edit the target for Surgical pathology, Routine").click()
    field(page, "Working days").fill("3")
    field(page, "Reason for change").fill("Agreed with the synthetic clinics")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Target changed: Surgical pathology, Routine")).to_be_visible()
    expect(history.get_by_text("Agreed with the synthetic clinics")).to_be_visible()

    page.goto("/")
    table = page.locator('[data-figure="work_by_stage"]')
    expect(table.get_by_role("columnheader", name="Overdue / Due today")).to_be_visible()
    link = table.locator("a[data-due]").first
    count = int(link.inner_text())
    state = link.get_attribute("data-due")
    link.click()
    expect(page).to_have_url(re.compile(rf"/cases/\?.*due={state}"))
    if count:
        rows = page.locator("table[data-vr-grid] tbody tr")
        expect(rows).to_have_count(count)
        word = "Overdue" if state == "overdue" else "Due today"
        for index in range(count):
            expect(rows.nth(index)).to_contain_text(word)
    else:
        expect(page.get_by_text("No matching cases")).to_be_visible()


def test_pathologist_opens_the_worklist_from_a_due_count(page: Page, demo):
    sign_in(page, "demo_pathologist", demo.password)
    page.goto("/")
    due = page.locator(".vr-queue-due").first
    expect(due).to_be_visible()
    link = due.locator('a[data-due="today"]')
    count = int(link.inner_text().split()[0])
    link.click()
    expect(page).to_have_url(re.compile(r"/review/\?.*due=today"))
    if count:
        expect(page.locator("table[data-vr-grid] tbody tr")).to_have_count(count)
        expect(page.locator("table[data-vr-grid] tbody")).to_contain_text("Due today")


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_turnaround_pages_and_due_lists_fit_a_phone(page: Page, demo, phone, scheme):
    from catalog.models import TurnaroundTarget

    target = TurnaroundTarget.objects.order_by("pk").first()
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        "/reference-data/turnaround/",
        "/reference-data/turnaround/working-days/",
        "/reference-data/turnaround/targets/new/",
        f"/reference-data/turnaround/targets/{target.pk}/edit/",
        "/cases/?due=overdue",
        "/review/unassigned/?due=today",
    ):
        page.goto(url)
        check(page, url, problems)
    page.context.clear_cookies()
    sign_in(page, "demo_pathologist", demo.password)
    for url in ("/", "/review/?due=today"):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
