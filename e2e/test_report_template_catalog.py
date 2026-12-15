"""Staff browse saved report templates with the keyboard at wide and narrow widths."""

import re

import pytest
from conftest import DESKTOP, THEMES, Lab
from helpers import contrast_ratio, grid_search, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import PHONES, check, colour, filter_button

pytestmark = pytest.mark.django_db(transaction=True)

ORIGINAL = "Demonstration — Fold diagram"
CURRENT = "Demonstration — " + "Paperfold" * 11
QUESTION = "Shape" * 100


def make_versions():
    from accounts.models import User
    from catalog.report_templates import (
        Condition,
        Item,
        Kind,
        Option,
        Section,
        create_template,
        current_template,
        frozen_template,
        retire_template,
        update_template,
    )
    from catalog.selectors import offered_case_types

    keeper = User.objects.get(username="demo_supervisor")
    case_type = offered_case_types().first()
    choice = Item("Which colour?", Kind.MULTIPLE, False, options=(Option("Blue"), Option("Amber")))
    sections = [
        Section(
            "Paper",
            [
                choice,
                Item(
                    QUESTION,
                    Kind.NUMBER,
                    True,
                    unit="cm",
                    condition=Condition(choice.key, choice.options[0].key),
                ),
                Item("Fold date", Kind.DATE, False),
            ],
        )
    ]
    fields = {
        "code": "PAPER-FOLD",
        "protocol_name": "Paper design",
        "edition": "First",
        "case_types": {case_type.pk: case_type.revision},
        "procedures": {},
        "sections": sections,
    }
    record = create_template(actor=keeper, name=ORIGINAL, **fields)
    definition = frozen_template(current_template(record))
    record = update_template(
        actor=keeper,
        template_id=record.pk,
        expected_revision=record.revision,
        reason="Updated paper wording",
        name=CURRENT,
        **{**fields, "sections": definition.sections},
    )
    return retire_template(
        actor=keeper,
        template_id=record.pk,
        expected_revision=record.revision,
        reason="Retired the example",
    )


def follow(page, link):
    link.focus()
    expect(link).to_be_focused()
    page.keyboard.press("Enter")


def check_page(page, label, viewport, problems):
    if viewport["width"] < 576:
        check(page, label, problems)
    else:
        assert page.evaluate("document.documentElement.scrollWidth") <= viewport["width"], label


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("viewport", [DESKTOP, *PHONES], ids=lambda size: f"{size['width']}px")
def test_staff_read_preview_and_exact_earlier_version(page: Page, demo: Lab, viewport, theme):
    record = make_versions()
    phone = viewport["width"] < 576
    page.set_viewport_size(viewport)
    page.emulate_media(color_scheme=theme)
    sign_in(page, "demo_pathologist", demo.password)
    page.goto("/reference-data/report-templates/")
    tabs = page.get_by_role("navigation", name="Reference data lists")
    expect(tabs.get_by_role("link", name="Report templates")).to_have_attribute(
        "aria-current", "page"
    )
    problems = []

    if phone:
        button = filter_button(page)
        button.focus()
        page.keyboard.press("Enter")
        sheet = page.get_by_role("dialog", name="Filter and sort")
        expect(sheet).to_be_visible()
        search = sheet.get_by_role("searchbox")
    else:
        search = grid_search(page, "Filter report templates")
    search.fill("PAPER-FOLD")
    search.press("Enter")
    expect(page).to_have_url(re.compile(r"[?&]q=PAPER-FOLD"))
    check_page(page, "report templates list", viewport, problems)

    follow(page, page.get_by_role("rowheader").get_by_role("link", name=CURRENT))
    expect(page.get_by_role("heading", level=1, name=CURRENT)).to_be_visible()
    breadcrumb = page.get_by_role("navigation", name="Breadcrumb")
    expect(breadcrumb.get_by_role("link", name="Report templates")).to_have_attribute(
        "href", re.compile(r"/report-templates/\?q=PAPER-FOLD")
    )
    definition = page.get_by_role("region", name="Definition preview")
    expect(definition.get_by_text(QUESTION, exact=True)).to_be_visible()
    expect(definition.get_by_text("Number with unit · Required")).to_be_visible()
    expect(definition.get_by_text("Multiple choices · Optional")).to_be_visible()
    expect(definition.get_by_text("Date · Optional")).to_be_visible()
    expect(
        definition.get_by_text(
            "Shown only if the answer to “Which colour?” (section 1, question 1) includes “Blue”."
        )
    ).to_be_visible()
    assert (
        contrast_ratio(
            colour(page, '[aria-labelledby="definition-preview-heading"] .vr-muted', "color"),
            colour(page, '[aria-labelledby="definition-preview-heading"]', "backgroundColor"),
        )
        >= 4.5
    )
    check_page(page, "current report template", viewport, problems)

    follow(page, page.get_by_role("link", name="Version history"))
    expect(page.get_by_role("heading", level=1, name="Version history")).to_be_visible()
    expect(breadcrumb.get_by_role("link", name=CURRENT)).to_be_visible()
    expect(page.get_by_text("Retired the example")).to_be_visible()
    expect(page.get_by_text("Updated paper wording")).to_be_visible()
    assert page.locator(".vr-table-wrap").evaluate(
        "(table) => table.scrollWidth <= table.clientWidth"
    )
    check_page(page, "report template version history", viewport, problems)

    follow(page, page.get_by_role("link", name="Version 2", exact=True))
    expect(page.get_by_role("heading", level=1, name=f"{CURRENT}, version 2")).to_be_visible()
    expect(breadcrumb.get_by_role("link", name=CURRENT)).to_be_visible()
    check_page(page, "earlier report template with a long name", viewport, problems)
    follow(page, breadcrumb.get_by_role("link", name="Version history"))

    follow(page, page.get_by_role("link", name="Version 1", exact=True))
    expect(page).to_have_url(re.compile(rf"/report-templates/{record.pk}/versions/1/"))
    expect(page.get_by_role("heading", level=1, name=f"{ORIGINAL}, version 1")).to_be_visible()
    expect(page.get_by_text("Earlier version", exact=True)).to_be_visible()
    expect(page.get_by_text("Retired the example")).to_have_count(0)
    check_page(page, "earlier report template version", viewport, problems)
    assert not problems, "\n".join(problems)
    assert not page.console_errors
