"""A dialog redraw with no typing must still honor keyboard focus and discard protection."""

import pytest
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import Page, expect

from accounts.models import User
from catalog.report_templates import Item, Kind, Option, Section, create_template
from catalog.selectors import offered_case_types


@pytest.mark.django_db(transaction=True)
def test_keyboard_preview_and_button_only_change_offer_discard(page: Page, sign_in_as):
    sign_in_as("supervisor")
    case_type = offered_case_types().exclude(kind="clinical").first()
    template = create_template(
        actor=User.objects.get(username="demo_supervisor"),
        code="DIALOG-FOCUS",
        name="Demonstration — Paper focus",
        case_types={case_type.pk: case_type.revision},
        sections=[Section("Appearance", [Item("Paper shape", Kind.TEXT, False)])],
    )
    page.goto(reverse("catalog:report-template-edit", args=[template.pk]))
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Template name")).to_be_focused()
    dialog.get_by_role("button", name="Preview", exact=True).press("Enter")
    expect(dialog.get_by_role("heading", name="Unsaved preview")).to_be_focused()
    dialog.get_by_role("button", name="Add section", exact=True).press("Enter")
    added = dialog.get_by_role("group", name="Section 2", exact=True)
    expect(field(added, "Section name")).to_be_focused()
    page.keyboard.press("Escape")
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")
    expect(discard.get_by_role("button", name="Keep editing")).to_be_focused()
    discard.get_by_role("button", name="Discard changes").press("Enter")
    expect(page).to_have_url(reverse("catalog:report-template-detail", args=[template.pk]))
    assert template.revisions.count() == 1
    assert page.console_errors == []


@pytest.mark.django_db(transaction=True)
def test_long_choice_wording_and_selected_option_remain_visible_on_a_phone(page: Page, sign_in_as):
    page.set_viewport_size({"width": 360, "height": 800})
    sign_in_as("supervisor")
    case_type = offered_case_types().exclude(kind="clinical").first()
    question = "Which pattern can be seen on the longer edge of this demonstration paper sheet?"
    source = Item(question, Kind.SINGLE, True, options=(Option("Stripes"), Option("Spots")))
    template = create_template(
        actor=User.objects.get(username="demo_supervisor"),
        code="DIALOG-PATTERN",
        name="Demonstration — Paper pattern",
        case_types={case_type.pk: case_type.revision},
        sections=[Section("Pattern", [source, Item("Details", Kind.TEXT, False)])],
    )
    page.goto(reverse("catalog:report-template-edit", args=[template.pk]))
    dialog = page.locator("#vr-form-dialog")
    dialog.get_by_role("button", name="Choose condition", exact=True).press("Enter")
    choice = field(dialog, "Show only if")
    expect(choice).to_be_focused()
    summary = dialog.locator("[data-condition-summary]")
    for label in ("Stripes", "Spots"):
        option = f"Section 1, question 1 · {question} is “{label}”"
        pick(choice, label=option)
        expect(summary).to_have_text(f"Selected condition · {option}")
        expect(summary).to_be_visible()
        assert summary.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    assert template.revisions.count() == 1
    assert page.console_errors == []
