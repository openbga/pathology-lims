"""Follow a received block through Microtomy and check an independent slide at Staining."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import open_help
from test_phone_layout import check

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
from catalog.selectors import current_revision
from consultations.tests.arrivals import MARKING, item
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, gross

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def outside_work(accessioner, consultation_args, he, histotechnologist):
    case = accession_case(
        actor=accessioner,
        **consultation_args(
            items=[
                item(kind="tissue"),
                item("block", "block"),
                item("slide", stain_revision=current_revision(he).pk),
            ]
        ),
    )
    block = case.parts.get().blocks.get()
    cut(histotechnologist, case, block, kind="unstained")
    return case


def microtomy_from_dashboard(page, user, case):
    sign_in(page, user.username, PASSWORD)
    page.goto(reverse("dashboard"))
    page.get_by_role("link", name="Blocks to cut", exact=False).click()
    assert page.url.endswith("?waiting=first_slides")
    expect(page.get_by_role("heading", name="Microtomy", level=1)).to_be_visible()
    waiting = page.locator('select[name="waiting"]')
    expect(waiting).to_have_value("first_slides")
    expect(waiting.locator("option:checked")).to_have_text("New slides")
    return page.get_by_role("link", name=f"{case.number}-A1", exact=True)


def open_individual_cut(page, block_link):
    block_link.click()
    expect(page.get_by_role("link", name="Cut first slides", exact=True)).to_have_count(0)
    page.get_by_role("link", name="Cut slides from block A1", exact=True).click()
    expect(page.get_by_role("button", name="Record slides", exact=True)).to_be_visible()


def test_received_material_at_the_bench(page, view, histotechnologist, outside_work):
    case = outside_work
    block_link = microtomy_from_dashboard(page, histotechnologist, case)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    open_help(page)
    expect(page.get_by_role("dialog", name="Page documentation")).to_contain_text(
        "Use Cut slides on the block"
    )
    page.keyboard.press("Escape")
    expect(block_link).to_be_visible()
    problems = []
    if view.phone:
        check(page, "Filtered microtomy", problems)
    open_individual_cut(page, block_link)

    page.goto(reverse("histology:case", args=[case.pk]))
    grossing = page.locator("main")
    expect(grossing.get_by_text("Containers", exact=True)).to_be_visible()
    expect(grossing.get_by_text("Container label", exact=True)).to_have_count(0)
    expect(grossing).not_to_contain_text(MARKING.strip())
    if view.phone:
        check(page, "Consultation grossing", problems)

    page.goto(reverse("histology:staining-case", args=[case.pk]))
    page.get_by_role("link", name="Verify identifier for slide A-1", exact=True).click()
    expect(page.get_by_text("From part", exact=False)).to_have_count(0)
    open_help(page)
    expect(page.get_by_role("dialog", name="Page documentation")).to_contain_text(
        "The header shows the source when one is recorded."
    )
    page.keyboard.press("Escape")
    identifier = field(page, "Identifier")
    identifier.fill(f"{case.number}-A-1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    if view.phone:
        check(page, "Consultation staining verification", problems)
    assert not problems, problems
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_received_block_filter_and_cut_action_without_javascript(
    page, histotechnologist, outside_work
):
    block_link = microtomy_from_dashboard(page, histotechnologist, outside_work)
    open_individual_cut(page, block_link)


@pytest.mark.parametrize("width", [360, 390])
def test_microtomy_receipt_digits_and_age_remain_readable_on_a_phone(
    page, width, histotechnologist, outside_work, accessioner, accession_args, supervisor
):
    received_at = timezone.now() - timedelta(hours=3, minutes=14)
    ordinary = accession_case(
        actor=accessioner,
        **accession_args(received_at=received_at, collected_on=timezone.localdate(received_at)),
    )
    gross(supervisor, ordinary, ordinary.parts.get(), ["Example block", "Example second block"])
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(color_scheme="dark")
    microtomy_from_dashboard(page, histotechnologist, outside_work)
    rows = page.locator('table[data-vr-grid="histology.microtomy"] tbody tr')
    expect(rows).to_have_count(3)
    receipts = rows.locator("td:has(time)")
    expect(receipts).to_have_count(3)
    expect(rows.filter(has_text=ordinary.number).locator("td:has(time)").first).to_contain_text(
        re.compile(r"\d+\s+hours,\s+\d+\s+minutes")
    )
    page.evaluate("document.fonts.ready")
    for receipt in receipts.all():
        # Range geometry catches disjoint lines inside visible numbers and elapsed-time units.
        tokens = receipt.evaluate(
            r"""cell => {
                const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
                const {left, right} = cell.getBoundingClientRect();
                const tokens = [];
                while (walker.nextNode()) {
                    const node = walker.currentNode;
                    const pattern = /\d{4}-\d{2}-\d{2}|\d{2}:\d{2}|\d+\s+[a-z]+/g;
                    for (const match of node.textContent.matchAll(pattern)) {
                        const range = document.createRange();
                        range.setStart(node, match.index);
                        range.setEnd(node, match.index + match[0].length);
                        const rects = Array.from(range.getClientRects());
                        tokens.push({
                            text: match[0],
                            visible: rects.length === 1 && rects[0].left >= left
                                && rects[0].right <= right
                        });
                    }
                }
                return tokens;
            }"""
        )
        assert len(tokens) >= 3
        assert all(token["visible"] for token in tokens), (width, tokens)
    problems = []
    check(page, "Microtomy receipt values", problems)
    assert not problems, problems
