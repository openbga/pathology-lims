"""The Rejected slides list under Staining and checking: its tab, the seeded rows, the phone
layout, the date filter, and who may read it."""

import datetime
import re

import pytest
from helpers import field, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

SEEDED = ("DEMO-REQ-003", "DEMO-REQ-019")  # the demonstration cases whose slides the seed rejects


def seeded_numbers() -> list[str]:
    from cases.models import Case

    return [
        Case.objects.get(is_demonstration=True, submitter_reference=reference).number
        for reference in SEEDED
    ]


def tabs(page: Page):
    return page.get_by_role("navigation", name="Staining and checking lists")


def test_supervisor_reads_the_rejected_slides(page: Page, demo, view):
    ready, cut_again = seeded_numbers()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/histology/staining/")
    expect(page.get_by_role("heading", level=1, name="Staining and checking")).to_be_visible()
    expect(tabs(page).get_by_role("link", name="Queue")).to_have_attribute("aria-current", "page")
    tabs(page).get_by_role("link", name="Rejected slides").click()
    expect(page).to_have_url(re.compile(r"/histology/rejected/$"))
    expect(tabs(page).get_by_role("link", name="Rejected slides")).to_have_attribute(
        "aria-current", "page"
    )
    expect(tabs(page).get_by_role("link", name="Queue")).not_to_have_attribute(
        "aria-current", "page"
    )

    table = page.get_by_role("table", name="Rejected slides")
    expect(table.locator("tbody tr")).to_have_count(2)
    for number in (ready, cut_again):
        expect(table.get_by_role("link", name=number, exact=True)).to_be_visible()
    expect(table).to_contain_text("Demonstration reason: folded section across the epidermis.")
    expect(table).to_contain_text("Demonstration reason: chatter across the deeper section.")
    expect(table).to_contain_text("Not cut again yet")
    expect(page.locator(".vr-pagination .vr-count").first).to_contain_text("of 2")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    # The Queue tab goes back.
    tabs(page).get_by_role("link", name="Queue").click()
    expect(page).to_have_url(re.compile(r"/histology/staining/$"))
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def test_the_date_filter_narrows_the_rejected_slides(page: Page, demo):
    """A rejected slide cannot be edited, so both seeded rejections fall on today: a range that
    includes today keeps both, one that starts tomorrow or ends yesterday leaves none."""
    from django.utils import timezone

    from cases.days import laboratory_date

    today = laboratory_date(timezone.now())
    day = datetime.timedelta(days=1)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/histology/rejected/")
    table = page.get_by_role("table", name="Rejected slides")
    expect(table.locator("tbody tr")).to_have_count(2)

    field(page, "Rejected from").fill((today - day).isoformat())
    field(page, "Rejected to").fill(today.isoformat())
    field(page, "Rejected to").press("Enter")
    expect(page).to_have_url(re.compile(rf"rejected_to={today.isoformat()}"))
    expect(table.locator("tbody tr")).to_have_count(2)

    field(page, "Rejected from").fill((today + day).isoformat())
    field(page, "Rejected to").fill("")
    field(page, "Rejected from").press("Enter")
    expect(page).to_have_url(re.compile(rf"rejected_from={(today + day).isoformat()}"))
    expect(page.get_by_text("No rejected slides match these filters")).to_be_visible()
    expect(table).to_have_count(0)

    page.goto(f"/histology/rejected/?rejected_to={(today - day).isoformat()}")
    expect(page.get_by_text("No rejected slides match these filters")).to_be_visible()


def test_a_pathologist_has_no_rejected_slides_tab(page: Page, demo):
    sign_in(page, "demo_pathologist", demo.password)
    response = page.goto("/histology/rejected/")
    assert response.status == 403
    page.goto("/histology/staining/")
    expect(page.get_by_role("link", name="Rejected slides")).to_have_count(0)
