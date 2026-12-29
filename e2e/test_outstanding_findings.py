"""Seeded outstanding findings through both dashboards and the case call log."""

import re

import pytest
from conftest import View
from django.contrib.auth.models import Group
from django.urls import reverse
from helpers import field, grid_search, pick, sign_in
from playwright.sync_api import Page, expect
from test_dashboard import figure_count, list_total

from accounts.models import User
from cases.seed import demo_cases
from clinical.seed import CASE as FLAGGED
from reports.call_seed import ANSWERED, OUTSTANDING
from reports.dashboard import ALL_OUTSTANDING_FINDINGS, MY_OUTSTANDING_FINDINGS

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "has_touch": True}


def tab_to(page, target):
    for _ in range(120):
        if target.evaluate("element => element === document.activeElement"):
            break
        page.keyboard.press("Tab")
    expect(target).to_be_focused()


def fit(page, view):
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def test_seeded_dashboards_open_the_same_case_and_its_call_log(page: Page, demo, view: View):
    cases = demo_cases((OUTSTANDING, ANSWERED, FLAGGED))
    pending, answered = cases[OUTSTANDING], cases[ANSWERED]
    listing = page.get_by_role("heading", level=1, name="Outstanding findings")

    # A supervisor's list also has the clinical case with a flagged result.
    for role, figure, scope, listed in (
        ("pathologist", MY_OUTSTANDING_FINDINGS, "mine", [pending.number]),
        ("supervisor", ALL_OUTSTANDING_FINDINGS, "all", [pending.number, cases[FLAGGED].number]),
    ):
        page.context.clear_cookies()
        sign_in(page, f"demo_{role}", demo.password)
        tile = page.locator(f'[data-figure="{figure.key}"]')
        count = figure_count(tile)
        assert count == len(listed)
        expect(tile).to_contain_text(f"{count} demonstration")
        expect(tile).to_contain_text("Oldest flagged")
        expect(tile).to_have_attribute("href", re.compile(rf"scope={scope}$"))
        assert tile.bounding_box()["height"] >= 44
        fit(page, view)

        definitions = page.get_by_role("button", name="Queue definitions")
        definitions.press("Enter")
        sheet = page.get_by_role("dialog", name="Queue definitions")
        expect(sheet.get_by_text(figure.label, exact=True)).to_be_visible()
        definition = sheet.locator("dd").filter(has_text=figure.definition)
        priority = definition.get_by_role("link", name="1 ahead of Routine")
        expect(priority).to_have_attribute("href", re.compile(rf"scope={scope}&ahead=yes$"))
        priority.press("Enter")
        expect(listing).to_be_visible()
        assert list_total(page) == 1
        page.go_back()
        if sheet.is_visible():
            page.keyboard.press("Escape")
        # Begin at the page's first tab stop and exercise the actual tab order.
        page.reload()
        tab_to(page, tile)
        page.keyboard.press("Enter")

        expect(listing).to_be_visible()
        fit(page, view)
        rows = page.locator("main .vr-row-link")
        expect(rows).to_have_count(count)
        assert sorted(rows.all_text_contents()) == sorted(listed)
        assert list_total(page) == count
        expect(page.get_by_role("row", name=re.compile(pending.number))).to_contain_text(
            "demonstration"
        )
        expect(page.get_by_text(answered.number, exact=True)).to_have_count(0)
        expect(page.get_by_text("Demonstration follow-up", exact=False)).to_have_count(0)

        help_button = page.get_by_role("button", name="Help", exact=True)
        help_button.press("Enter")
        help_panel = page.get_by_role("dialog", name="Page documentation")
        expect(
            help_panel.get_by_role("heading", name="Review the oldest outstanding case")
        ).to_be_visible()
        page.keyboard.press("Escape")
        expect(help_button).to_be_focused()
        row = rows.filter(has_text=pending.number)
        if view.phone:
            assert row.bounding_box()["height"] >= 44
            row.tap()
        else:
            row.press("Enter")
        expect(page).to_have_url(re.compile(reverse("reports:call_log", args=[pending.pk]) + "$"))
        expect(page.get_by_role("heading", level=1, name="Call log")).to_be_visible()
        expect(
            page.get_by_role("region", name=re.compile("^Significant findings"))
        ).to_contain_text("Outstanding")
        fit(page, view)
        assert page.console_errors == []


def test_filter_sheet_keeps_the_current_scope_for_a_dual_role_reader(page: Page, demo, view: View):
    # Start from Mine, which is not the default for a person who is also a supervisor.
    user = User.objects.get(username="demo_pathologist")
    user.groups.add(Group.objects.get(name="supervisor"))
    sign_in(page, user.username, demo.password)
    case = demo_cases((OUTSTANDING,))[OUTSTANDING]
    page.goto(reverse("reports:outstanding_findings", query={"scope": "mine", "ahead": "yes"}))

    button = page.get_by_role("button", name=re.compile("^Filter and sort"))
    sheet = page.get_by_role("dialog", name="Filter and sort")
    scope = sheet if view.phone else page

    def open_filters():
        if view.phone:
            button.tap()
            expect(sheet).to_be_visible()
            # Bootstrap moves focus to the sheet when the opening transition finishes.
            expect(sheet).to_be_focused()

    if view.phone:
        expect(button).to_be_visible()
        assert button.bounding_box()["height"] >= 44
    open_filters()
    if view.phone:
        expect(sheet.get_by_role("heading", name="Sort by")).to_be_visible()

    bar = scope.get_by_role("search", name="Filter outstanding findings")
    apply_filters = bar.get_by_role("button", name="Apply")
    search = grid_search(page, "Filter outstanding findings")
    search.fill(case.number)
    tab_to(page, apply_filters)
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"\bscope=mine\b"))
    expect(page).to_have_url(re.compile(r"\bahead=yes\b"))
    expect(page).to_have_url(re.compile(r"\bq=" + case.number))
    assert list_total(page) == 1

    open_filters()
    clear_all = bar.get_by_role("link", name="Clear all")
    expect(clear_all).to_have_attribute(
        "href", reverse("reports:outstanding_findings", query={"scope": "mine"})
    )
    tab_to(page, clear_all)
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"\?scope=mine$"))
    assert list_total(page) == 1

    open_filters()
    pick(field(bar, "Cases"), value="all")
    tab_to(page, apply_filters)
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"\bscope=all\b"))
    assert list_total(page) == 2  # with the clinical case
    fit(page, view)
