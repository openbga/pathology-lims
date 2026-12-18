"""Record a slide from the seeded gynecologic case with the keyboard in both themes."""

import pytest
from django.urls import reverse
from helpers import check_direct_form_dialog, field, native_select
from playwright.sync_api import expect
from test_phone_layout import PHONES, check

from cases.models import Case
from cytology.models import GynecologyScreen
from histology.models import Slide

pytestmark = pytest.mark.django_db(transaction=True)

GYNECOLOGY_SLIDE_DIALOGS = {"histology:gynecology-slide"}


def phone_layout(page, view, area):
    if not view.phone:
        return
    problems = []
    for size in PHONES:
        page.set_viewport_size(size)
        check(page, f"{area} at {size['width']}px", problems)
    page.set_viewport_size(view.viewport)
    assert not problems, "\n".join(problems)


def test_record_slide_from_the_seeded_part(page, view, sign_in_as):
    case = Case.objects.get(
        is_demonstration=True, gynecology_workflow__isnull=False, submitter_reference="DEMO-REQ-006"
    )
    assert not GynecologyScreen.objects.filter(case=case).exists()
    assert not Slide.objects.filter(part__case=case).exists()
    sign_in_as("cytotechnologist")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    check_direct_form_dialog(
        page,
        reverse("histology:gynecology-slide", args=[case.pk, case.parts.get(designator="A").pk]),
        title="Record slide",
        destination=reverse("histology:slides", args=[case.pk]),
    )
    page.goto(reverse("cases:detail", args=[case.pk]))
    main = page.get_by_role("main")
    main.get_by_role("link", name="Slides", exact=True).click()
    expect(main.get_by_role("heading", level=1)).to_have_text(f"Slides · {case.number}")
    panel = main.get_by_role("region", name=f"Part {case.number}-A")
    expect(panel.get_by_text("Liquid-based", exact=True)).to_be_visible()
    expect(panel.get_by_text("No slides recorded.", exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Grossing page")).to_have_count(0)
    expect(main.get_by_role("link", name="Scan preparations")).to_have_count(0)
    phone_layout(page, view, "empty Slides page")

    opener = panel.get_by_role("link", name="Record slide for part A")
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Record slide")
    expect(dialog).to_be_visible()
    expect(field(dialog, "Stain revision")).to_be_focused()
    expect(dialog.get_by_text("Liquid-based", exact=True)).to_be_visible()
    expect(dialog.get_by_text("A-1", exact=True)).to_be_visible()
    phone_layout(page, view, "slide editor")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()

    page.keyboard.press("Enter")
    expect(field(dialog, "Stain revision")).to_be_focused()
    submit = dialog.get_by_role("button", name="Record slide", exact=True)
    submit.press("Enter")
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    stain = field(dialog, "Stain revision")
    expect(stain).to_be_focused()
    stain.press("ArrowDown")
    expect(dialog.get_by_role("option", name="Select a stain revision")).to_be_visible()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(native_select(stain)).not_to_have_value("")
    submit.press("Enter")

    expect(dialog).to_be_hidden()
    expect(panel.get_by_text("A-1", exact=True)).to_be_visible()
    expect(main.get_by_text("In histology", exact=True)).to_be_visible()
    expect(main.get_by_text("Ready for review", exact=True)).to_have_count(0)
    phone_layout(page, view, "recorded slide")
    slide = Slide.objects.get(part__case=case)
    assert slide.number == 1 and slide.kind == "liquid_based" and slide.block_id is None
