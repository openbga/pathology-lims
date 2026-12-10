"""Gross a demonstration part with its blocks, withdraw one, add another, at the grossing bench."""

import re

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_gross_a_part_with_blocks(page, demo, view):
    from cases.models import Case

    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-002")
    grossed = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    problems = []
    sign_in(page, "demo_pathologists_assistant", demo.password)
    page.goto("/histology/grossing/")
    expect(page.get_by_role("heading", level=1, name="Grossing")).to_be_visible()
    # The seeded grossing left the first case out of the queue; the second waits in it.
    expect(page.get_by_role("link", name=grossed.number, exact=True)).to_have_count(0)
    if view.phone:
        check(page, "Grossing queue", problems)
    page.get_by_role("link", name=case.number, exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"Grossing · {case.number}")).to_be_visible()
    expect(page.get_by_text("Demonstration requisition.")).to_be_visible()
    if view.phone:
        check(page, "Grossing page", problems)
    page.get_by_role("link", name="Gross part A", exact=True).click()

    field(page, "Gross description").fill(
        "Demonstration description. Received in formalin, three tan mucosal fragments, "
        "the largest 4 mm. Submitted entirely."
    )
    page.get_by_label("Submitted entirely", exact=True).check()
    page.get_by_label("No, none is kept", exact=True).check()
    field(page, "Block A1").fill("Two fragments")
    page.get_by_role("button", name="Add block", exact=True).click()
    expect(field(page, "Block A1")).to_have_value("Two fragments")
    field(page, "Block A2").fill("One fragment")
    if view.phone:
        check(page, "Gross a part", problems)
    page.get_by_role("button", name="Save grossing", exact=True).click()
    expect(page.get_by_text("Part A grossed with 2 blocks.")).to_be_visible()
    blocks = page.get_by_role("table", name="Blocks of part A")
    expect(blocks.get_by_role("rowheader", name="A1", exact=True)).to_be_visible()
    expect(blocks.get_by_role("rowheader", name="A2", exact=True)).to_be_visible()

    page.get_by_role("link", name="Withdraw block A2").click()
    field(page, "Reason for withdrawing").fill("Fragment placed in the wrong cassette.")
    page.get_by_role("button", name="Withdraw block", exact=True).click()
    expect(page.get_by_text("Block A2 withdrawn.")).to_be_visible()
    expect(blocks.get_by_text("Fragment placed in the wrong cassette.")).to_be_visible()

    page.get_by_role("link", name="Add blocks to part A").click()
    # A withdrawn block keeps its number: the next block is A3.
    field(page, "Block A3").fill("Fragment from block A2, recut")
    if view.phone:
        check(page, "Add blocks", problems)
    page.get_by_role("button", name="Add blocks", exact=True).click()
    expect(page.get_by_text("Blocks added to part A: A3.")).to_be_visible()
    expect(blocks.get_by_role("rowheader", name="A3", exact=True)).to_be_visible()
    if view.phone:
        check(page, "Grossing page with blocks", problems)
    assert not problems, problems

    page.get_by_role("button", name="Reveal the patient name").click()
    expect(page.locator("#grossing-patient-name")).to_contain_text(case.patient.family_name)
    page.goto("/histology/grossing/")
    expect(page.get_by_role("link", name=case.number, exact=True)).to_have_count(0)
    page.goto(f"/histology/grossing/?q={case.number}")
    expect(page.get_by_text(re.compile("Nothing to gross|No matching cases"))).to_be_visible()
