"""The grossing form never silently renumbers an entry when a cell block arrives."""

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import expect
from test_phone_layout import check

from accounts.models import User
from cases.days import laboratory_date
from cases.models import Case
from cases.seed import demo_cases
from cases.services import accession_case
from histology.cytology import preparation_options, record_cell_block
from histology.models import Block, Grossing

pytestmark = pytest.mark.django_db(transaction=True)


def fresh_part():
    example = demo_cases(["DEMO-REQ-018"])["DEMO-REQ-018"]
    source = example.parts.get(designator="A")
    received = timezone.now()
    receipt = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=example.client_id,
        patient=example.patient_id,
        case_type=example.case_type_id,
        priority=example.priority_id,
        collected_on=laboratory_date(received),
        received_at=received,
        received_via="courier",
        demonstration=True,
        parts=[
            dict(
                site_text="Example source",
                procedure=source.procedure_id,
                fixative=source.fixative_id,
            )
        ],
    )
    return Case.objects.get(pk=receipt.pk).parts.get()


def add_cell_block(part, note):
    actor = User.objects.get(username="demo_cytotechnologist")
    return record_cell_block(
        actor=actor,
        case_id=part.case_id,
        part_id=part.pk,
        evidence=preparation_options(actor, part.case_id)[part.pk].block_evidence,
        content_note=note,
    )


def check_help(page, wording):
    button = page.get_by_role("button", name="Help", exact=True)
    button.click()
    expect(page.get_by_text(wording)).to_be_visible()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-expanded", "false")


def test_cell_blocks_before_and_during_grossing(page, sign_in_as, view):
    sign_in_as("pathologists_assistant")
    part = fresh_part()
    add_cell_block(part, "First cell block")
    if view.phone:
        page.set_viewport_size({"width": 360, "height": 844})
    page.goto(reverse("histology:case", args=[part.case_id]))
    blocks = page.get_by_role("table", name="Blocks of part A")
    expect(blocks.get_by_text("First cell block")).to_be_visible()
    expect(blocks.get_by_role("link", name="Withdraw block A1")).to_be_visible()
    expect(page.get_by_text("Cytotechnologists can record cell blocks")).to_be_visible()
    check_help(page, "Cell blocks can appear before grossing")
    problems = []
    if view.phone:
        check(page, "Cell blocks before grossing", problems)

    page.goto(reverse("histology:gross", args=[part.case_id, part.pk]))
    field(page, "Gross description").fill("Demonstration gross record.")
    page.get_by_label("Submitted entirely", exact=True).check()
    page.get_by_label("No, none is kept", exact=True).check()
    field(page, "Block A2").fill("Additional block")
    add_cell_block(part, "Second cell block")
    save = page.get_by_role("button", name="Save grossing", exact=True)
    save.press("Enter")
    alert = page.get_by_role("alert").filter(has_text="its next block is now A3")
    expect(alert).to_be_focused()
    expect(field(page, "Block A3")).to_have_value("Additional block")
    expect(field(page, "Gross description")).to_have_value("Demonstration gross record.")
    assert not Grossing.objects.filter(part=part).exists()
    check_help(page, "Existing cell blocks count toward submission.")
    if view.phone:
        check(page, "Revised block numbers", problems)
        page.set_viewport_size({"width": 430, "height": 844})
        check(page, "Revised block numbers", problems)
    save.press("Enter")
    expect(blocks.get_by_text("Second cell block")).to_be_visible()
    expect(blocks.get_by_text("Additional block")).to_be_visible()
    assert list(Block.objects.filter(part=part).values_list("number", "content_note")) == [
        (1, "First cell block"),
        (2, "Second cell block"),
        (3, "Additional block"),
    ]
    assert not problems, problems
    assert not page.console_errors
