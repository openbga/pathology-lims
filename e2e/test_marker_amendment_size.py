"""Navigate marker groups on the signed demonstration case with and without scripts."""

import pytest
from conftest import NARROW, View
from helpers import field, native_select, sign_in
from playwright.sync_api import Page, expect
from test_further_addendum import help_for
from test_keyboard_focus import assert_focus_ring
from test_report_addenda import check_layout
from test_sign_out import header

pytestmark = pytest.mark.django_db(transaction=True)


def issue_report(demo):
    from accounts.models import User
    from cases.seed import demo_cases
    from catalog.services import create_stain
    from histology.models import Slide
    from reports.models import AmendmentCategory
    from reports.tests.conftest import sign
    from reports.tests.test_marker_amendment_size import record_outputs

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    bench = User.objects.get(username="demo_histotechnologist")
    stain = create_stain(
        actor=User.objects.get(username="demo_supervisor"),
        code="EXAMPLE-GROUP",
        name="Demonstration group marker",
        kind="ihc",
    )
    source = Slide.objects.get(part__case=case, checked_at__isnull=False)
    outputs = record_outputs(signer, bench, case, source, stain)
    original = sign(signer, case, password=demo.password)
    category = AmendmentCategory.objects.get(code="DEMO-CARE-DETAIL")
    return case, signer, outputs, original, category


def open_draft(page, demo):
    from django.urls import reverse

    from reports.tests.amendments import saved

    case, signer, outputs, original, category = issue_report(demo)
    saved(signer, case, original, category=category)
    sign_in(page, signer.username, demo.password)
    page.goto(reverse("reports:amend", args=[original.number]))
    return outputs[0], outputs[-1]


def test_edit_first_and_last_marker_by_keyboard(page: Page, demo, view: View):
    first, last = open_draft(page, demo)
    initial = field(page, f"Marker intensity ({first})")
    final = field(page, f"Marker proportion ({last})")
    group = field(page, "Output group")
    show = page.get_by_role("button", name="Show outputs")
    save = header(page).get_by_role("button", name="Save changes")
    review = header(page).get_by_role("button", name="Review amendment")
    expect(initial).to_be_visible()
    expect(final).to_have_count(0)
    check_layout(page, view, "Marker group", primary=review, links=(show,))
    help_for(page, "reports-amend", "Show outputs")
    initial.fill("+00.0200")
    save.press("Enter")
    expect(initial).to_have_value("+00.0200")
    expect(native_select(group)).to_have_value("1")
    group.press("Space")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(native_select(group)).to_have_value("2")
    assert_focus_ring(show)
    show.press("Enter")
    expect(final).to_be_visible()
    expect(show).to_be_focused()
    expect(initial).to_have_count(0)
    assert "+00.0200" not in page.content()
    check_layout(page, view, "Last marker", primary=review, links=(show,))
    final.fill("-0.000")
    save.press("Enter")
    expect(final).to_have_value("-0.000")
    review.press("Enter")
    summary = page.get_by_role("region", name="Review amendment")
    for text in ("Updated site", first, "+00.0200", last, "-0.000"):
        expect(summary).to_contain_text(text)
    assert not page.console_errors


def test_marker_groups_without_javascript(browser, browser_context_args, demo):
    with browser.new_context(
        **(
            browser_context_args
            | {"java_script_enabled": False, "viewport": {"width": 360, "height": 800}}
        )
    ) as context:
        page = context.new_page()
        first, last = open_draft(page, demo)
        initial = field(page, f"Marker text ({first})")
        final = field(page, f"Marker text ({last})")
        group = field(page, "Output group")
        show = page.get_by_role("button", name="Show outputs")
        expect(initial).to_be_visible()
        field(page, "Site (A)").fill("Example revised site")
        group.press("2")
        expect(group).to_have_value("2")
        show.press("Enter")
        expect(final).to_be_visible()
        expect(show).to_be_focused()
        expect(initial).to_have_count(0)
        expect(field(page, "Site (A)")).to_have_value("Example revised site")
        final.fill("Example revised wording.")
        group.press("1")
        expect(group).to_have_value("1")
        show.press("Enter")
        expect(
            page.get_by_text("Save your marker changes before switching groups.")
        ).to_be_visible()
        expect(final).to_have_value("Example revised wording.")
        header(page).get_by_role("button", name="Save changes").press("Enter")
        expect(group).to_have_value("2")
        group.press("1")
        show.press("Enter")
        expect(initial).to_be_visible()
        header(page).get_by_role("button", name="Review amendment").press("Enter")
        summary = page.get_by_role("region", name="Review amendment")
        expect(summary).to_contain_text("Example revised site")
        expect(summary).to_contain_text("Example revised wording.")


@pytest.mark.parametrize("visible_conflict", [True, False], ids=["both", "other"])
def test_reapply_conflicting_groups_on_a_phone(page: Page, demo, visible_conflict):
    from django.urls import reverse

    from reports.tests.addenda import addendum
    from reports.tests.amendments import amendment, saved

    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    case, signer, outputs, original, category = issue_report(demo)
    target = addendum(signer, case, original, password=demo.password)
    first, last = (f"marker:{output}:intensity" for output in (outputs[0], outputs[-1]))
    saved(
        signer,
        case,
        target,
        category=category,
        values=[
            (first + "_unit", "Example first"),
            (last + "_unit", "Example last"),
            (f"marker:{outputs[-1]}:proportion", "-0.010"),
        ],
    )
    remove = [last, last + "_unit"]
    if visible_conflict:
        remove.extend([first, first + "_unit"])
    source = amendment(
        signer,
        case,
        original,
        category=category,
        password=demo.password,
        values=[(key, "") for key in remove],
    )
    sign_in(page, signer.username, demo.password)
    page.goto(reverse("reports:amend", args=[target.number]))
    leave = field(page, "Leave the listed changes in the previous draft revision")
    save = header(page).get_by_role("button", name="Save changes")
    expect(leave).not_to_be_checked()
    expect(page.get_by_role("main")).to_contain_text("Example last")
    check_layout(page, View(NARROW, "dark"), "Marker conflicts", primary=save)
    field(page, f"I checked {source.number} and want to apply these changes to it.").check()
    label, value = (
        ("Marker intensity", "+0.00") if visible_conflict else ("Marker text", "New first result.")
    )
    entry = field(page, f"{label} ({outputs[0]})")
    entry.fill(value)
    save.press("Enter")
    expect(field(page, "Output group")).to_have_attribute("aria-invalid", "true")
    expect(entry).to_have_value(value)
    expect(leave).not_to_be_checked()
    leave.check()
    save.press("Enter")
    expect(leave).to_have_count(0)
    header(page).get_by_role("button", name="Review amendment").press("Enter")
    summary = page.get_by_role("region", name="Review amendment")
    expect(summary).to_contain_text(value)
    expect(summary).to_contain_text("Example first")
    expect(summary).to_contain_text("-0.010")
    expect(summary).not_to_contain_text("Example last")
    assert not page.console_errors
