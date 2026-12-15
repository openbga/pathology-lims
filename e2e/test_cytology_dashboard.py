"""Cytotechnologists use both dashboard links with keyboard and touch layouts."""

import re

import pytest
from django.urls import reverse
from helpers import grid_search
from playwright.sync_api import expect
from test_cytology_grossing import fresh_part
from test_cytology_pages import read_help
from test_dashboard import figure_count, list_total
from test_phone_layout import PHONES, check, filter_button

from accounts.models import User
from catalog.models import Stain
from cytology.tests.screen_helpers import details, direct, screen
from histology.tests.test_staining_services import done

pytestmark = pytest.mark.django_db(transaction=True)
LABEL = "Non-gynecologic cases to screen"


def test_screening_dashboard_links_and_status(page, sign_in_as, view):
    part = fresh_part()
    case = part.case
    screener = User.objects.get(username="demo_cytotechnologist")
    slide = direct(screener, part, Stain.objects.get(code="HE"))
    sign_in_as("cytotechnologist")
    dashboard = reverse("dashboard")
    queue = reverse("cytology:screening")
    detail_url = reverse("cytology:case", args=[case.pk])
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])

    def figure():
        return page.get_by_role("region", name="Work", exact=True).get_by_role("link", name=LABEL)

    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.locator(".vr-dashboard")).to_have_attribute("data-role", "cytotechnologist")
    expect(page.get_by_role("region", name="At risk", exact=True)).to_have_count(0)
    expect(figure()).to_have_attribute("href", queue)
    expect(figure()).to_contain_text("Oldest received")
    expect(figure()).to_contain_text("demonstration record")
    before = figure_count(figure())
    assert before >= 1
    if view.phone:
        check(page, "Screening dashboard", problems)

    definitions = page.get_by_role("button", name="Queue definitions", exact=True)
    definitions.press("Enter")
    sheet = page.get_by_role("dialog", name="Queue definitions")
    definition = sheet.locator("dl > div").filter(has=page.get_by_text(LABEL, exact=True))
    expect(definition.get_by_text("Each case counts once.", exact=False)).to_be_visible()
    ahead = definition.get_by_role("link", name=re.compile(r"\d+ ahead of"))
    before_ahead = int(ahead.inner_text().split()[0].replace(",", ""))
    assert before_ahead >= 1
    await_url = re.compile(r"/cytology/screening/\?ahead=yes$")
    ahead.press("Enter")
    expect(page).to_have_url(await_url)
    assert list_total(page) == before_ahead
    expect(page.get_by_role("link", name=case.number, exact=True)).to_be_visible()

    page.goto(dashboard)
    figure().press("Enter")
    assert list_total(page) == before
    row = page.get_by_role("rowheader", name=case.number)
    expect(row).to_contain_text("(demonstration)")
    expect(row.get_by_role("link")).to_have_attribute("href", detail_url)
    read_help(page, "Find non-gynecologic cytology cases with preparations that need screening.")
    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Screening list", problems)

    if view.phone:
        toggle = filter_button(page)
        toggle.press("Enter")
        filters = page.get_by_role("dialog", name="Filter and sort")
        expect(filters).to_be_visible()
        expect(filters).to_be_focused()
        page.keyboard.press("Escape")
        expect(toggle).to_be_focused()
        toggle.press("Enter")
        expect(filters).to_be_visible()
    search = grid_search(page, "Filter the screening queue")
    search.fill(case.number.lower())
    search.press("Enter")
    assert list_total(page) == 1
    row.get_by_role("link").press("Enter")
    expect(page.get_by_role("heading", name="Cytology", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="A-1", exact=True)).to_be_visible()

    details(screener, part)
    done(User.objects.get(username="demo_histotechnologist"), case, slide)
    screen(screener, case)
    page.goto(dashboard)
    expect(figure()).to_be_visible()
    assert figure_count(figure()) == before - 1
    figure().press("Enter")
    assert list_total(page) == before - 1
    expect(page.get_by_role("link", name=case.number, exact=True)).to_have_count(0)

    page.goto(f"{queue}?ahead=invalid")
    expect(page.get_by_role("alert")).to_contain_text("These filters cannot be applied")
    expect(page.get_by_role("table", name="Screening")).to_have_count(0)
    assert not problems, problems
    assert not page.console_errors
