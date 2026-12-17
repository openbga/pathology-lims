"""Staff non-gynecologic cytology on desktop and phones in both themes."""

import re
from decimal import Decimal

import pytest
from django.urls import reverse
from helpers import field, native_select, pick
from playwright.sync_api import expect
from test_cytology_grossing import fresh_part
from test_phone_layout import check
from test_report_delivery import _help

from accounts.models import User
from cytology.models import PartRecord, Screening
from cytology.parts import part_records, record_part
from histology.models import Slide
from histology.tests.test_staining_services import done

pytestmark = pytest.mark.django_db(transaction=True)

CYTOLOGY_DIALOGS = {
    "cytology:part-record",
    "cytology:direct",
    "cytology:cell-block",
    "cytology:screening-action",
}


def read_help(page, wording):
    toggle = page.get_by_role("button", name="Help", exact=True)
    toggle.click()
    expect(page.get_by_text(wording, exact=False)).to_be_visible()
    page.keyboard.press("Escape")
    expect(toggle).to_have_attribute("aria-expanded", "false")


def open_form(page, gesture, title):
    gesture.press("Enter")
    dialog = page.get_by_role("dialog", name=title)
    expect(dialog).to_be_visible()
    return dialog


def check_adequacy(scope, text):
    value = scope.locator("dd.vr-verbatim").filter(has_text="Synthetic observation.")
    expect(value).to_be_visible()
    expect(value).to_have_css("white-space", "break-spaces")
    assert value.text_content() == text


def test_recording_and_stale_screening_dialogs(page, sign_in_as, view, live_server):
    part = fresh_part()
    case = part.case
    sign_in_as("cytotechnologist")
    if view.phone:
        page.set_viewport_size({"width": 360, "height": 844})
    problems = []
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Cytology", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Cytology", exact=True)).to_be_visible()
    read_help(page, "Find the parts and preparations of a non-gynecologic cytology case")
    if view.phone:
        check(page, "Cytology case", problems)
    page.get_by_role("link", name="Part A", exact=True).press("Enter")

    details = page.get_by_role("link", name="Record part details", exact=True)
    dialog = open_form(page, details, "Record part details")
    _help(
        page, "cytology-part-record", "It does not copy the volume or screening notes.", dialog=True
    )
    expect(dialog).to_contain_text("The signed report does not copy this volume.")
    expect(dialog).to_contain_text("appears in the signed report.")
    expect(dialog).to_contain_text("Do not repeat the patient's name or identifiers here.")
    volume = field(dialog, "Volume")
    volume.fill("005.100")
    expect(volume).to_have_attribute("type", "text")
    expect(volume).to_have_attribute("inputmode", "decimal")
    assert volume.evaluate("(input) => !input.validity.stepMismatch")
    adequacy = "Synthetic observation.\n\n  Second line."
    field(dialog, "Adequacy").fill(adequacy)
    if view.phone:
        check(page, "Part details dialog", problems)
    dialog.get_by_role("button", name="Record part details", exact=True).press("Enter")
    expect(page.get_by_text("Part details recorded.", exact=True)).to_be_visible()
    check_adequacy(page, adequacy)
    entered = PartRecord.objects.get(part=part)
    assert entered.volume == "005.100" and entered.volume_value == Decimal("5.1")

    direct = page.get_by_role("link", name="Record direct preparation", exact=True)
    dialog = open_form(page, direct, "Record direct preparation")
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(direct).to_be_focused()
    dialog = open_form(page, direct, "Record direct preparation")
    kind = native_select(field(dialog, "Preparation type"))
    stain = native_select(field(dialog, "Stain revision"))
    expect(kind).to_have_value("")
    expect(stain).to_have_value("")
    if view.phone:
        check(page, "Direct preparation dialog", problems)
    pick(kind, value="cytospin")
    first = stain.locator("option").filter(has_text=re.compile(r"\(HE\), revision \d+")).first
    pick(stain, value=first.get_attribute("value"))
    dialog.get_by_role("button", name="Record direct preparation", exact=True).press("Enter")
    expect(page.get_by_text("Direct preparation recorded.", exact=True)).to_be_visible()

    cell = page.get_by_role("link", name="Record cell block", exact=True)
    dialog = open_form(page, cell, "Record cell block")
    field(dialog, "What the block holds").fill("Synthetic material.")
    if view.phone:
        check(page, "Cell block dialog", problems)
    dialog.get_by_role("button", name="Record cell block", exact=True).press("Enter")
    expect(page.get_by_text("Cell block recorded.", exact=True)).to_be_visible()
    if view.phone:
        check(page, "Part record", problems)
    slide = Slide.objects.get(part=part, block=None)
    bench = User.objects.get(username="demo_histotechnologist")
    done(bench, case, slide)

    page.get_by_role("navigation", name="Breadcrumb").get_by_role("link", name="Cytology").press(
        "Enter"
    )
    expect(page.get_by_role("link", name="A1", exact=True)).to_be_visible()
    page.get_by_role("link", name="A-1", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Current checked slides")).to_be_visible()
    check_adequacy(page, adequacy)
    if view.phone:
        page.set_viewport_size({"width": 430, "height": 844})
        check(page, "Preparation record", problems)

    start = page.get_by_role("link", name="Record screening", exact=True)
    dialog = open_form(page, start, "Record screening")
    submit = dialog.get_by_role("button", name="Record screening", exact=True)
    check_adequacy(dialog, adequacy)
    _help(page, "cytology-screen", "The signed report includes adequacy.", dialog=True)
    expect(dialog).to_contain_text("The signed report does not copy screening notes.")
    expect(dialog).to_contain_text("Do not repeat the patient's name or identifiers here.")
    notes = field(dialog, "Screening notes")
    notes.fill("Unsubmitted screening wording.")
    submit.press("Enter")
    expect(notes).to_have_value("Unsubmitted screening wording.")
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    assert not Screening.objects.filter(case=case).exists()
    if view.phone:
        check(page, "Screening dialog with validation", problems)

    screener = User.objects.get(username="demo_cytotechnologist")
    current = next(row for row in part_records(screener, case.pk) if row.part_id == part.pk)
    record_part(
        actor=screener,
        case_id=case.pk,
        part_id=part.pk,
        evidence=current.evidence,
        volume=entered.volume,
        adequacy="Revised synthetic observation.",
        reason="Corrected the example wording.",
    )
    reviewed = dialog.get_by_label("I reviewed the checked slides listed above")
    reviewed.check()
    submit.press("Enter")
    expect(dialog.get_by_text("Nothing was saved.", exact=False)).to_be_visible()
    expect(notes).to_have_count(0)
    expect(dialog.get_by_text("Unsubmitted screening wording.")).to_have_count(0)
    assert "Unsubmitted screening wording." not in page.evaluate(
        "() => JSON.stringify([localStorage, sessionStorage])"
    )
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(start).to_be_focused()

    # Without JavaScript, the same action is a full-page form with the same guarded POST.
    with page.context.browser.new_context(
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
        java_script_enabled=False,
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as fallback_context:
        fallback = fallback_context.new_page()
        path = reverse("cytology:screening-action", args=[case.pk, "slide", slide.pk, "screen"])
        fallback.goto(path)
        expect(fallback.get_by_role("heading", name="Record screening")).to_be_visible()
        expect(field(fallback, "Screening notes")).to_have_value("")
        field(fallback, "Screening notes").fill("Current example screening.")
        fallback.get_by_label("I reviewed the checked slides listed above").check()
        fallback.get_by_role("button", name="Record screening", exact=True).press("Enter")
        expect(fallback.get_by_text("Screening recorded.", exact=True)).to_be_visible()
        expect(fallback.get_by_text("Current example screening.", exact=True)).to_be_visible()

        page.reload()
        expect(page.get_by_text("Current example screening.", exact=True)).to_be_visible()
        assert Screening.objects.get(case=case).recorded_by_id == screener.pk
        if view.phone:
            check(page, "Screening history", problems)

        # Leave the preparation open in this tab while the other tab corrects the notes.
        fallback.get_by_role("link", name="Correct screening notes").press("Enter")
        field(fallback, "Screening notes").fill("Updated example.\n  Second line.")
        reason = "Example.\n" + "x" * 991
        field(fallback, "Reason").fill(reason)
        fallback.get_by_label("I reviewed the checked slides listed above").check()
        fallback.get_by_role("button", name="Correct screening notes").press("Enter")
        expect(fallback.get_by_text("Screening notes corrected.", exact=True)).to_be_visible()
        assert Screening.objects.get(case=case, number=2).reason == reason
        fallback.get_by_role("link", name="Void screening").press("Enter")
        expect(fallback.get_by_text("2 · Notes corrected", exact=True)).to_be_visible()
        expect(fallback.get_by_text("Updated example. Second line.", exact=True)).to_be_visible()

    void = page.get_by_role("link", name="Void screening", exact=True)
    dialog = open_form(page, void, "Void screening")
    _help(page, "cytology-screen-void", "The latest entry may differ", dialog=True)
    expect(dialog.get_by_text("2 · Notes corrected", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Updated example. Second line.", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Current example screening.", exact=True)).to_have_count(0)
    dialog.get_by_role("button", name="Void screening", exact=True).press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    expect(dialog.get_by_text("Updated example. Second line.", exact=True)).to_be_visible()
    if view.phone:
        check(page, "Void screening with validation", problems)
    page.keyboard.press("Escape")
    expect(void).to_be_focused()
    assert not problems, problems
    assert not [message for message in page.console_errors if "409" not in message]
