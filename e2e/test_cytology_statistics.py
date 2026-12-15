"""Open the annual counts, recover an invalid year and download with the keyboard."""

import csv
import re

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import expect
from test_phone_layout import PHONES, check

from accounts.models import User
from cases.days import laboratory_date

pytestmark = pytest.mark.django_db(transaction=True)
TITLE = "Annual cytology statistics"
PAGE = "cytology:statistics"
CAPTIONS = ("Work recorded counts", "Cases first reported counts")


def test_annual_counts_and_download(page, sign_in_as, view):
    long_name = "Example" * 17
    User.objects.filter(username="demo_cytotechnologist").update(first_name=long_name)
    sign_in_as("pathologist")
    if view.phone:
        page.get_by_role("button", name="Menu", exact=True).press("Enter")
    page.locator(".vr-sidenav").get_by_role("link", name=TITLE).press("Enter")
    expect(page.get_by_role("heading", name=TITLE, level=1)).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    content = page.get_by_role("main")
    expect(content.get_by_text("Year to date", exact=True)).to_be_visible()
    expect(content.get_by_text("Demonstration", exact=True)).to_be_visible()
    year = field(page, "Year")
    current_year = laboratory_date(timezone.now()).year
    expect(year).to_have_value(str(current_year))

    work = page.get_by_role("table", name=CAPTIONS[0])
    expect(work.get_by_role("rowheader", name="Cases examined").first).to_be_visible()
    expect(work.get_by_text(re.compile(long_name)).first).to_be_visible()
    problems = []
    if view.phone:
        for viewport in PHONES:
            page.set_viewport_size(viewport)
            check(page, "Annual counts", problems)
            expect(work.locator('td[data-vr-label="Laboratory count"]').first).to_be_visible()
    else:
        assert page.locator(".vr-table-wrap").evaluate_all(
            "(tables) => tables.every(table => table.scrollWidth <= table.clientWidth)"
        )

    help_toggle = page.locator(".vr-topbar [data-vr-documentation-toggle]")
    help_toggle.press("Enter")
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_be_visible()
    expect(help_panel.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", "cytology-statistics"
    )
    expect(help_panel.get_by_text("Can supervise cytology", exact=False).first).to_be_visible()
    help_panel.get_by_role("button", name="Close documentation").press("Enter")
    expect(help_panel).to_be_hidden()
    expect(help_toggle).to_be_focused()

    download_link = page.get_by_role("link", name="Download CSV", exact=True)
    with page.expect_download() as downloading:
        download_link.press("Enter")
    download = downloading.value
    assert download.suggested_filename == f"cytology-statistics-{current_year}.csv"
    with download.path().open(newline="", encoding="utf-8") as source:
        exported = list(csv.DictReader(source))
    visible = [
        row.locator("th, td").all_text_contents()
        for caption in CAPTIONS
        for row in page.get_by_role("table", name=caption).locator("tbody tr").all()
    ]
    for values in visible:
        if values[4] == "—":
            values[4] = ""
    assert visible == [list(row.values())[7:] for row in exported]
    assert all(row["demonstration"] == row["partial"] == "true" for row in exported)
    assert not page.console_errors

    year.fill("20x0")
    with page.expect_response(re.compile(r"/cytology/statistics/\?year=20x0$")) as invalid:
        year.press("Enter")
    assert invalid.value.status == 400
    expect(year).to_be_focused()
    expect(year).to_have_value("20x0")
    expect(year).to_have_attribute("aria-invalid", "true")
    expect(content.get_by_text("Enter a year with four digits", exact=False)).to_be_visible()
    expect(download_link).to_have_count(0)
    expect(page.get_by_role("table", name=CAPTIONS[0])).to_have_count(0)
    if view.phone:
        check(page, "Invalid annual year", problems)

    earlier = str(current_year - 1)
    year.fill(earlier)
    page.keyboard.press("Tab")
    show = page.get_by_role("button", name="Show year", exact=True)
    expect(show).to_be_focused()
    show.press("Enter")
    expect(page).to_have_url(re.compile(re.escape(reverse(PAGE, query={"year": earlier})) + "$"))
    expect(content.get_by_text("No recorded activity for this year", exact=True)).to_be_visible()
    expect(content.get_by_text("Year to date", exact=True)).to_have_count(0)
    expect(download_link).to_have_attribute(
        "href", reverse("cytology:statistics-csv", query={"year": earlier})
    )
    if view.phone:
        check(page, "Empty annual year", problems)
    assert not problems, "\n".join(problems)
    assert page.console_errors == [
        "Failed to load resource: the server responded with a status of 400 (Bad Request)"
    ]
