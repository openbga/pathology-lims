"""Review a changed procedure and its wording before retrying a preserved grossing form."""

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_phone_layout import check

from accounts.models import User
from cases.models import Case
from cases.tests.issued import correct_part
from catalog.models import Procedure
from histology.models import Grossing
from snippets.models import Scope, Target
from snippets.services import create_snippet

pytestmark = pytest.mark.django_db(transaction=True)

CODE = "REVIEW"
ORIGINAL = "First demonstration wording."
REVISED = "Second demonstration wording."


def insert_wording(page, description, view):
    description.fill("/" + CODE)
    description.press("End")
    if view.phone:
        page.get_by_role("button", name="Insert snippet in Gross description", exact=True).click()
    else:
        description.press("Alt+Enter")


@pytest.mark.parametrize(
    ("action", "sequence", "label", "success"),
    [
        ("gross", 2, "Save grossing", "Part A grossed with 1 block."),
        ("correct", 1, "Save correction", "Gross description of part A corrected."),
    ],
)
def test_procedure_change_keeps_draft_and_offers_new_wording(
    page, sign_in_as, view, action, sequence, label, success
):
    sign_in_as("pathologists_assistant")
    case = Case.objects.get(submitter_reference=f"DEMO-REQ-{sequence:03d}", is_demonstration=True)
    part = case.parts.get(designator="A")
    supervisor = User.objects.get(username="demo_supervisor")
    new_procedure = Procedure.objects.create(
        code="PROCEDURE-REVIEW", name="Demonstration procedure"
    )
    for procedure_id, text in ((part.procedure_id, ORIGINAL), (new_procedure.pk, REVISED)):
        create_snippet(
            supervisor,
            scope=Scope.SHARED,
            target=Target.GROSS,
            code=CODE,
            text=text,
            procedure_id=procedure_id,
        )
    before = Grossing.objects.filter(part=part).values("description", "revision").first()

    page.goto(reverse(f"histology:{action}", args=[case.pk, part.pk]))
    description = field(page, "Gross description")
    insert_wording(page, description, view)
    expect(description).to_have_value(ORIGINAL)
    if action == "gross":
        page.get_by_label("Submitted entirely", exact=True).check()
        page.get_by_label("No, none is kept", exact=True).check()
        other_field = field(page, "Block A1")
    else:
        other_field = field(page, "Reason for the correction")
    other_field.fill("Demonstration note.")

    correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=part.pk,
        procedure=new_procedure.pk,
        reason="The example procedure was entered in error.",
    )
    save = page.get_by_role("button", name=label, exact=True)
    save.click()

    alert = page.get_by_role("alert").filter(has_text="The procedure for this part changed")
    expect(alert).to_be_focused()
    expect(alert.get_by_text("The procedure for this part changed")).to_be_visible()
    expect(page.get_by_text(new_procedure.name, exact=True)).to_be_visible()
    expect(description).to_have_value(ORIGINAL)
    expect(other_field).to_have_value("Demonstration note.")
    assert Grossing.objects.filter(part=part).values("description", "revision").first() == before

    help_button = page.get_by_role("button", name="Help", exact=True)
    help_button.click()
    expect(help_button).to_have_attribute("aria-expanded", "true")
    tip = page.get_by_text("If the procedure changes, review the current procedure")
    expect(tip).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_button).to_have_attribute("aria-expanded", "false")
    if view.phone:
        problems = []
        check(page, "Grossing procedure change", problems)
        assert problems == []

    page.get_by_text("Available snippets for Gross description", exact=True).click()
    expect(page.locator(f"[data-snippet-code='{CODE}']")).to_have_text(REVISED)
    insert_wording(page, description, view)
    expect(description).to_have_value(REVISED)
    save.click()
    expect(page.get_by_text(success, exact=True)).to_be_visible()
    assert Grossing.objects.get(part=part).description == REVISED
    assert page.console_errors == []
