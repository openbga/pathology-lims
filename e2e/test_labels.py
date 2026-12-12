"""Configure trial label stock and issue PDFs from both benches without a printer."""

import re

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import PHONES, check

from cases.models import Case
from labels.models import LabelIssue

pytestmark = pytest.mark.django_db(transaction=True)


def issue(page, path):
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith(path),
    ) as pdf_response:
        page.get_by_role("button", name="Open label PDF", exact=True).click()
    response = pdf_response.value
    assert response.status == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline;")
    assert "no-store" in response.headers["cache-control"]


def print_button(page):
    button = page.get_by_role("button", name="Open label PDF", exact=True)
    expect(button).to_have_count(1)
    expect(button).to_have_attribute("form", "label-print-form")
    assert button.evaluate(
        "(el) => el.parentElement.matches('.vr-page-actions') && el.form?.method === 'post'"
    )
    return button


def check_phone_print_controls(page, view, problems):
    button = print_button(page)
    thumbbar = page.get_by_role("navigation", name="Quick actions")
    for size in (*PHONES, view.viewport):
        page.set_viewport_size(size)
        width = size["width"]
        expect(button).to_have_css("position", "fixed")
        action = button.bounding_box()
        bar = thumbbar.bounding_box()
        find = thumbbar.get_by_role("link", name="Find").bounding_box()
        assert action and bar and find
        assert action["height"] >= 44
        assert bar["y"] <= action["y"] < action["y"] + action["height"] <= size["height"]
        assert find["x"] + find["width"] <= action["x"] < action["x"] + action["width"] <= width
        labels = page.locator('label[for^="label-item-"]').all()
        assert labels
        for label in labels:
            box = label.bounding_box()
            assert box and box["height"] >= 44 and box["width"] >= 44, (width, box)
        check(page, f"Label selection at {width}px", problems)


def test_label_layout_print_and_reprint_at_both_benches(page, demo, view):
    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    part = case.parts.order_by("sequence").first()
    container_url = reverse("labels:print", args=[case.pk, "container"])
    reason = "Demonstration label damaged."
    problems = []

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("labels:layout-list"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("table", name="Current label layouts")).to_be_visible()
    if view.phone:
        check(page, "Label layouts", problems)
    page.get_by_role("link", name="Container", exact=True).click()
    expect(page.get_by_text("Demonstration layout", exact=True).first).to_be_visible()
    page.get_by_role("link", name="Change layout").click()
    dialog = page.get_by_role("dialog", name="Change container label layout")
    expect(dialog).to_be_visible()
    field(dialog, "Width (mm)").fill("60")
    pick(field(dialog, "Barcode"), label="Code 128")
    field(dialog, "Reason").fill("Measured the trial bench stock.")
    if view.phone:
        check(page, "Change container label layout", problems)
    dialog.get_by_role("button", name="Save layout").click()
    expect(page.get_by_role("heading", level=1, name="Container label layout")).to_be_visible()
    expect(page.get_by_text("Measured the trial bench stock.")).to_be_visible()
    expect(page.get_by_text("Revision 1", exact=True)).to_be_visible()
    expect(page.get_by_text("Revision 2", exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_pathologists_assistant", demo.password)
    page.goto(reverse("histology:case", args=[case.pk]))
    page.get_by_role("link", name="Print labels").click()
    expect(
        page.get_by_role("heading", level=1, name=f"Container labels · {case.number}")
    ).to_be_visible()
    expect(page.locator("main")).not_to_contain_text(case.patient.family_name)
    expect(page.get_by_text(re.compile("60 × 32 mm · Code 128 · Revision 2"))).to_be_visible()
    expect(page.get_by_text("Demonstration record", exact=True)).to_be_visible()
    selected = page.get_by_role("checkbox", name=f"Select {part.label}", exact=True)
    print_button(page)
    if view.phone:
        check_phone_print_controls(page, view, problems)
    selected.focus()
    page.keyboard.press("Space")
    expect(selected).to_be_checked()
    issue(page, container_url)
    first = LabelIssue.objects.get(part=part)
    assert first.ordinal == 1 and first.pages == part.containers
    assert first.actor.username == "demo_pathologists_assistant"

    page.context.clear_cookies()
    page.goto("/")
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(reverse("histology:slides", args=[case.pk]))
    page.get_by_role("link", name="Print labels").click()
    expect(
        page.get_by_role("heading", level=1, name=f"Slide labels · {case.number}")
    ).to_be_visible()
    expect(page.get_by_role("cell", name=re.compile(r"^(?:Stain )?HE$")).first).to_be_visible()
    if view.phone:
        check(page, "Slide labels", problems)
    page.get_by_role("link", name="Cassette labels", exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=f"Cassette labels · {case.number}")
    ).to_be_visible()
    page.get_by_role("link", name="Container labels", exact=True).click()
    expect(page.get_by_text(f"First issue · {part.label}")).to_be_visible()
    if view.phone:
        checkbox_id = selected.get_attribute("id")
        page.locator(f'label[for="{checkbox_id}"]').click(position={"x": 5, "y": 36})
        expect(selected).to_be_checked()
    else:
        selected.check()
    print_button(page).click()
    reprint_reason = field(page, "Reprint reason")
    expect(reprint_reason).to_be_focused()
    expect(page.get_by_text("Give a reason.", exact=True)).to_be_visible()
    expect(selected).to_be_checked()
    assert LabelIssue.objects.filter(part=part).count() == 1
    print_button(page)
    if view.phone:
        check_phone_print_controls(page, view, problems)

    reprint_reason.fill(reason)
    issue(page, container_url)
    second = LabelIssue.objects.get(part=part, ordinal=2)
    assert second.reason == reason and second.actor.username == "demo_histotechnologist"
    page.goto(container_url)
    page.get_by_role("link", name="Refresh print counts").click()
    expect(page.get_by_text(f"Reprint · {part.label}")).to_be_visible()
    expect(page.get_by_text(reason, exact=True)).to_be_visible()
    if view.phone:
        check(page, "Print history", problems)
    assert not problems, problems
    assert page.console_errors == []
