"""A supervisor reviews issued reports with the keyboard and corrects a decision without JS."""

import re

import pytest
from django.urls import reverse
from helpers import check_direct_form_dialog, field, grid_search, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import (
    CORRELATION_LISTS,
    PHONES,
    THUMBBAR,
    check,
    check_sort_filter_sheet,
    filter_button,
)

from cases.tests.conftest import PASSWORD
from cases.tests.conftest import accession_args as accession_args
from cases.tests.conftest import accessioner as accessioner
from cases.tests.conftest import clinic as clinic
from cases.tests.conftest import female as female
from cases.tests.conftest import formalin as formalin
from cases.tests.conftest import histotechnologist as histotechnologist
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import patient as patient
from cases.tests.conftest import punch as punch
from cases.tests.conftest import received as received
from cases.tests.conftest import routine as routine
from cases.tests.conftest import supervisor as supervisor
from cases.tests.conftest import surgical as surgical
from cytology.tests.conftest import screener as screener
from cytology.tests.correlation_helpers import correlation_cases as correlation_cases
from histology.tests.conftest import he as he
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer

pytestmark = pytest.mark.django_db(transaction=True)

CORRELATION_DIALOGS = {"cytology:correlation-action"}


def check_help(page, scope, label):
    button = scope.get_by_role("button", name="Help", exact=True)
    button.press("Enter")
    help_panel = page.get_by_role("dialog", name="Page documentation")
    help_panel.get_by_role("searchbox", name="Find a field or action").fill(label)
    expect(help_panel.get_by_text(label, exact=True).first).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_panel).to_be_hidden()
    expect(button).to_be_focused()


def test_compare_case_and_correct_review(page, live_server, view, correlation_cases, signer):
    prior = correlation_cases.negative()
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    trigger_number = flagged.report.case.number
    pair_number = surgery.report.case.number
    prior_number = prior.report.case.number
    target = reverse("cytology:correlation-review", args=[flagged.pk, surgery.pk])
    sign_in(page, signer.username, PASSWORD)
    problems = []

    for url in CORRELATION_LISTS:
        page.goto(url)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        expect(
            page.get_by_role("heading", name="Correlations and look-back reviews", level=1)
        ).to_be_visible()
        row = page.locator("table.vr-table tbody tr").first
        expect(row).to_contain_text(trigger_number)
        if view.phone:
            for size in PHONES:
                page.set_viewport_size(size)
                assert row.bounding_box()["y"] < size["height"] - THUMBBAR - 80
                check(page, url, problems)
                check_sort_filter_sheet(page, url, size, problems)
        else:
            expect(page.get_by_role("columnheader", name="Finding signed")).to_be_visible()

    expect(row.get_by_text(flagged.number, exact=True)).to_be_visible()
    check_help(page, page, "Finding version")
    page.get_by_role("link", name=trigger_number, exact=True).press("Enter")
    check_help(page, page, "Earlier comparisons")
    expect(page.get_by_role("link", name=prior_number, exact=True)).to_be_visible()
    page.get_by_role("link", name=pair_number, exact=True).press("Enter")
    expect(page).to_have_url(re.compile(re.escape(target) + "$"))
    check_help(page, page, "Amendment unavailable")
    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Histology correlation", problems)

    check_direct_form_dialog(
        page,
        reverse("cytology:correlation-action", args=[flagged.pk, surgery.pk]),
        title="Record review",
        destination=target,
    )
    opener = page.get_by_role("link", name="Record review", exact=True)
    opener.press("Enter")
    dialog = page.get_by_role("dialog", name="Record review")
    result = field(dialog, "Outcome")
    expect(result).to_be_focused()
    expect(native_select(result)).to_have_value("")
    expect(dialog.get_by_text("No active categories", exact=True)).to_be_visible()
    check_help(page, dialog, "No active categories")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    opener.press("Enter")

    pick(result, "minor")
    field(dialog, "Cause or reason").fill("Synthetic cause for the comparison.")
    submit = dialog.get_by_role("button", name="Record review", exact=True)
    expect(submit).to_be_enabled()
    submit.press("Enter")
    impact = field(dialog, "Affects current care")
    expect(dialog.get_by_text("Choose Yes or No.", exact=True).first).to_be_visible()
    expect(impact).to_be_focused()
    expect(native_select(impact)).to_have_value("")
    expect(field(dialog, "Cause or reason")).to_have_value("Synthetic cause for the comparison.")
    if view.phone:
        check(page, "Record review validation", problems)
    pick(impact, "no")
    expect(submit).to_be_enabled()
    submit.press("Enter")
    expect(page.get_by_text("Review recorded.", exact=True)).to_be_visible()
    expect(page.get_by_text("Review 1 · Minor discrepancy", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()

    page.goto(CORRELATION_LISTS[0])
    if view.phone:
        filter_button(page).press("Enter")
    search = grid_search(page, "Filter correlations and look-back reviews")
    search.fill(pair_number.lower())
    search.press("Enter")
    expect(page.get_by_text("No reviews match these filters", exact=True)).to_be_visible()

    with page.context.browser.new_context(
        base_url=live_server.url,
        color_scheme=view.theme,
        java_script_enabled=False,
        storage_state=page.context.storage_state(),
        viewport=view.viewport,
    ) as context:
        native = context.new_page()
        native.goto(target)
        native.get_by_role("link", name="Correct review", exact=True).press("Enter")
        expect(native.get_by_role("heading", level=1, name="Correct review")).to_be_visible()
        field(native, "Outcome").select_option("unrelated")
        field(native, "Cause or reason").fill("Synthetic reason why these cases are unrelated.")
        field(native, "Correction reason").fill("Synthetic correction to the association.")
        correction = native.get_by_role("button", name="Correct review", exact=True)
        expect(correction).to_be_enabled()
        correction.press("Enter")
        expect(native.get_by_text("Review 2 · Not associated", exact=True)).to_be_visible()
        expect(native.get_by_text("Review 1 · Minor discrepancy", exact=True)).to_be_visible()
        expect(
            native.get_by_text("Synthetic correction to the association.", exact=True)
        ).to_be_visible()

    assert not problems, problems
    assert not page.console_errors


def test_replaced_finding_returns_to_current_work(
    page, live_server, view, correlation_cases, signer
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    sign_in(page, signer.username, PASSWORD)
    pair = reverse("cytology:correlation-review", args=[flagged.pk, surgery.pk])
    page.goto(pair)
    page.get_by_role("link", name="Record review", exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name="Record review")
    pick(field(dialog, "Outcome"), "agreement")
    private = "Unsaved synthetic comparison note."
    field(dialog, "Cause or reason").fill(private)
    with page.context.browser.new_context(
        base_url=live_server.url,
        color_scheme=view.theme,
        java_script_enabled=False,
        storage_state=page.context.storage_state(),
        viewport=view.viewport,
    ) as context:
        native = context.new_page()
        native.goto(pair)
        native.get_by_role("link", name="Record review", exact=True).press("Enter")
        field(native, "Outcome").select_option("agreement")
        field(native, "Cause or reason").fill(private)
        updated = amendment(
            signer, surgery.report.case, surgery, values=[("comment:A", "Updated example.")]
        )
        current = reverse("cytology:correlation-review", args=[flagged.pk, updated.pk])
        dialog.get_by_role("button", name="Record review", exact=True).press("Enter")
        expect(page).to_have_url(CORRELATION_LISTS[0])
        expect(page.get_by_text("This review is unavailable.", exact=False)).to_be_visible()
        expect(dialog).to_be_hidden()
        assert private not in page.content()
        assert private not in page.evaluate("() => JSON.stringify([localStorage, sessionStorage])")

        native.get_by_role("button", name="Record review", exact=True).press("Enter")
        back = native.get_by_role("link", name="Return to open reviews")
        expect(back).to_be_visible()
        assert private not in native.content()
        back.press("Enter")
        for browser_page in (page, native):
            expect(browser_page).to_have_url(CORRELATION_LISTS[0])
            expect(browser_page.locator(f'a[href="{current}"]')).to_be_visible()
            expect(browser_page.locator(f'a[href="{pair}"]')).to_have_count(0)
