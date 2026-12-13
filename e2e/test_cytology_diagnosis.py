"""Draft and review cytology as the assigned pathologist in both themes and at both widths."""

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_cytology_grossing import fresh_part
from test_diagnosis import diagnosis_panel, editor, history_panel, part_box, thumb
from test_portal_reports import check_layout
from test_report_delivery import _help, _press

from accounts.models import User
from catalog.selectors import default_stain
from cytology.tests.screen_helpers import details, direct, screen
from histology.tests.test_staining_services import done
from signout.models import Diagnosis

pytestmark = pytest.mark.django_db(transaction=True)

NOTE = "Internal example note for review."
CORRECTED = "Revised example staff note."
DRAFT = "Example diagnosis wording."
CHANGED = "Revised example diagnosis wording."


def test_screening_is_read_only_and_a_change_needs_fresh_review(page, sign_in_as, view):
    part = fresh_part()
    case = part.case
    screener = User.objects.get(username="demo_cytotechnologist")
    bench = User.objects.get(username="demo_histotechnologist")
    sign_in_as("pathologist")
    page.goto(reverse("signout:case", args=[case.pk]))
    _press(page, "Take this case", "button")
    expect(page.get_by_text("Part A needs a direct preparation or cell block.")).to_be_visible()
    expect(page.get_by_text("Not grossed yet")).to_have_count(0)
    _help(page, "signout-case", "Cytology screening")
    check_layout(page, view, "Cytology case review")
    add = page.get_by_role("link", name="Add a diagnosis", exact=True).first
    if view.phone:
        thumb(add, view.viewport, "Add a diagnosis")
    add.press("Enter")
    dialog = editor(page, f"Add a diagnosis to {case.number}")
    _help(page, "signout-diagnosis", "Review the current preparations", dialog=True)
    part_box(dialog, "A").press("Space")
    _press(dialog, "Save the diagnosis", "button")
    diagnosis = field(dialog, "Diagnosis")
    expect(diagnosis).to_be_focused()
    diagnosis.fill(DRAFT)
    details(screener, part, "Example adequacy.")
    done(bench, case, direct(screener, part, default_stain()))
    screen(screener, case, notes=NOTE)
    _press(dialog, "Save the diagnosis", "button")
    expect(
        dialog.get_by_role("alert").filter(has_text="Review the current preparations")
    ).to_be_visible()
    expect(part_box(dialog, "A")).to_be_focused()
    assert not Diagnosis.objects.filter(case=case).exists()
    review = dialog.get_by_role("region", name="Cytology screening")
    expect(review).to_contain_text("Example adequacy.")
    expect(review).to_contain_text(NOTE)
    expect(diagnosis).to_have_value(DRAFT)
    expect(field(dialog, "Comment")).to_have_value("")
    expect(field(dialog, "Microscopic description")).to_have_value("")
    check_layout(page, view, "Refreshed cytology editor")
    _press(dialog, "Save the diagnosis", "button")
    expect(page.get_by_text("Diagnosis drafted.")).to_be_visible()
    expect(diagnosis_panel(page)).not_to_contain_text(NOTE)
    expect(page.get_by_role("region", name="Cytology screening")).to_contain_text(NOTE)

    _press(page, "Change the diagnosis of part A")
    dialog = editor(page, f"Change the diagnosis of {case.number}")
    screen(screener, case, action="correct", notes=CORRECTED, reason="Corrected the entry.")
    field(dialog, "Diagnosis").fill(CHANGED)
    _press(dialog, "Save the diagnosis", "button")
    expect(dialog).to_contain_text(CORRECTED)
    expect(dialog).not_to_contain_text(NOTE)
    expect(field(dialog, "Diagnosis")).to_have_value(CHANGED)
    _press(dialog, "Save the diagnosis", "button")
    expect(page.get_by_text("Diagnosis changed.")).to_be_visible()
    _press(page, "Preview the report")
    preview = page.get_by_role("region", name="Cytology", exact=True)
    expect(preview).to_contain_text("Example adequacy.")
    expect(preview).to_contain_text("A-1")
    expect(diagnosis_panel(page)).to_contain_text(CHANGED)
    for omitted in (NOTE, CORRECTED, "Not grossed yet"):
        expect(page.get_by_text(omitted)).to_have_count(0)
    _help(page, "signout-preview", "Internal screening notes")
    check_layout(page, view, "Cytology draft report preview")

    _press(page, "Back to the case")
    remove = diagnosis_panel(page).get_by_role(
        "button", name="Remove the diagnosis of part A", exact=True
    )
    remove.press("Enter")
    confirm = page.get_by_role("dialog", name="Remove the diagnosis of part A?")
    expect(confirm).to_be_visible()
    check_layout(page, view, "Cytology removal")
    page.keyboard.press("Escape")
    expect(confirm).to_be_hidden()
    expect(remove).to_be_focused()
    remove.press("Enter")
    _press(confirm, "Remove the diagnosis of part A", "button")
    expect(page.get_by_text("Diagnosis removed.")).to_be_visible()
    expect(history_panel(page)).to_contain_text(CHANGED)
    expect(history_panel(page)).not_to_contain_text(CORRECTED)
    assert Diagnosis.objects.get(case=case).revisions.count() == 3
    stored = page.evaluate("() => JSON.stringify([localStorage, sessionStorage])")
    assert NOTE not in stored and CORRECTED not in stored
    assert not page.console_errors
