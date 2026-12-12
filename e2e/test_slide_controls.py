"""Follow the seeded control result between the dashboard, stain runs and case slides."""

import re
from itertools import pairwise

import pytest
from django.urls import reverse
from helpers import field, native_select
from playwright.sync_api import expect
from test_dashboard import figure_count, list_total
from test_documentation import help_id, open_help
from test_phone_layout import PHONES, check

from accounts.models import User
from cases.models import Case
from catalog.revisions import frozen
from histology.checking import record_stained
from histology.models import Slide
from stain_runs import services
from stain_runs.selectors import to_repeat
from stain_runs.tests.helpers import end_args, scan, start

pytestmark = pytest.mark.django_db(transaction=True)


def _phone(page, view, label):
    if not view.phone:
        return
    problems = []
    for size in PHONES:
        page.set_viewport_size(size)
        check(page, f"{label} at {size['width']}px", problems)
    page.set_viewport_size(view.viewport)
    assert not problems, problems


def _press(page, target, key="Enter"):
    target.focus()
    expect(target).to_be_focused()
    page.keyboard.press(key)


def _case(ref):
    return Case.objects.get(is_demonstration=True, submitter_reference=ref)


def _assert_phone_detail(page, *values, badge=None):
    for size in PHONES:
        page.set_viewport_size(size)
        boxes = []
        for value in values:
            expect(value).to_be_visible()
            box = value.bounding_box()
            assert box["width"] >= 44, (value.inner_text(), box)
            assert box["height"] <= 60, (value.inner_text(), box)
            boxes.append(box)
        for first, second in pairwise(boxes):
            assert abs(first["x"] - second["x"]) <= 1
            assert first["y"] + first["height"] <= second["y"] + 1
        if badge is not None:
            assert (
                badge.evaluate("""node => {
                const text = document.createRange();
                text.selectNode(node.lastChild);
                return text.getClientRects().length;
            }""")
                == 1
            )
        assert page.evaluate("document.documentElement.scrollWidth") <= size["width"]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_stain_run_detail_stacks_in_phone_table_cells(page, theme, sign_in_as):
    page.set_viewport_size(PHONES[0])
    page.emulate_media(color_scheme=theme)
    sign_in_as("histotechnologist")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    actor = User.objects.get(username="demo_histotechnologist")
    repeat = to_repeat(actor).get()
    slide = Slide.objects.select_related("stain_revision").get(pk=repeat["pk"])
    stain = frozen(slide.stain_revision)
    run_id = repeat["run_id"]

    page.goto(reverse("stain_runs:repeat"))
    failed = page.get_by_role("row").filter(has_text=repeat["identifier"])
    status = failed.get_by_text("Unacceptable", exact=True)
    _assert_phone_detail(
        page,
        status,
        failed.get_by_text(repeat["control_reference"], exact=True),
        failed.get_by_text("Positive reaction · Unacceptable", exact=True),
        failed.get_by_text("Negative reaction · Acceptable", exact=True),
        badge=status,
    )

    page.get_by_role("link", name="All runs", exact=True).click()
    run = page.get_by_role("link", name=f"Run {run_id}", exact=True)
    row = page.get_by_role("row").filter(has=run)
    _assert_phone_detail(
        page,
        row.get_by_text(f"{stain.code} · {stain.name}", exact=True),
        row.get_by_text(f"Revision {stain.sequence}", exact=True),
    )

    run.click()
    counted = (
        page.get_by_role("row")
        .filter(has_text=repeat["identifier"])
        .filter(has_text="The control was not acceptable.")
    )
    expect(counted).to_contain_text("This run")
    _assert_phone_detail(
        page,
        counted.get_by_text("The control was not acceptable.", exact=True),
        counted.get_by_text(repeat["control_reference"], exact=True),
        counted.get_by_text("Positive reaction · Unacceptable", exact=True),
        counted.get_by_text("Negative reaction · Acceptable", exact=True),
    )


def test_checking_offers_only_available_rows_and_keeps_control_history(page, view, sign_in_as):
    case = _case("DEMO-REQ-015")
    actor = User.objects.get(username="demo_histotechnologist")
    repeat = to_repeat(actor).get()
    assert repeat["case_id"] == case.pk
    ordinary = Slide.objects.get(part__case=case, block__number=1, number=1)
    record_stained(actor=actor, case_id=case.pk, slides=[ordinary.pk])

    sign_in_as("histotechnologist")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    tile = page.get_by_role("region", name="At risk").locator("[data-figure=slides_to_stain_again]")
    assert figure_count(tile) == 1
    expect(tile).to_contain_text("Slides to stain again after a control")
    expect(tile).to_contain_text("demonstration")
    _phone(page, view, "Histotechnologist dashboard")
    _press(page, tile)
    assert list_total(page) == 1
    row = page.get_by_role("row").filter(has_text=repeat["identifier"])
    expect(row).to_contain_text("Positive reaction")
    expect(row).to_contain_text("Negative reaction")
    expect(row).to_contain_text("Unacceptable")
    _phone(page, view, "Control not acceptable")
    _press(page, row.get_by_role("link", name=repeat["identifier"], exact=True))
    expect(page).to_have_url(re.compile(rf"#slide-{repeat['pk']}$"))

    check_queue = page.get_by_role("region", name=re.compile("^To check"))
    master = check_queue.get_by_role("checkbox", name="Select every available slide to check")
    on_offer = check_queue.get_by_role("checkbox", name="Select slide A1-1")
    blocked = check_queue.get_by_role("row").filter(has_text="A1-2")
    expect(blocked).to_contain_text("Checking blocked")
    expect(blocked.get_by_role("checkbox")).to_have_count(0)
    expect(blocked.locator(".vr-status")).to_have_text("Unacceptable")
    _phone(page, view, "Case Staining and checking")
    _press(page, master, "Space")
    expect(on_offer).to_be_checked()
    expect(check_queue.get_by_text("1 of 1 selected")).to_be_visible()

    field(check_queue, "Slide identifier").fill(repeat["identifier"])
    field(check_queue, "Slide identifier").press("Enter")
    expect(check_queue.locator("#id_identifier_error")).to_contain_text(
        "The control was not acceptable."
    )
    assert Slide.objects.get(pk=repeat["pk"]).checked_at is None
    _press(page, master, "Space")
    _press(page, check_queue.get_by_role("button", name="Record checked", exact=True))
    expect(page.get_by_text("1 slide recorded checked: A1-1.")).to_be_visible()
    expect(check_queue.get_by_role("button", name="Check slide", exact=True)).to_have_count(0)
    expect(
        check_queue.get_by_text("No slides are available to check.", exact=False)
    ).to_be_visible()

    open_help(page)
    assert help_id(page) == "histology-staining-case"
    expect(page.locator("#vr-documentation")).to_contain_text("Other runs")
    page.get_by_role("button", name="Close documentation").click()
    slide_row = page.locator(f"#slide-{repeat['pk']}")
    run_link = slide_row.get_by_role("link", name=f"Run {repeat['run_id']} for slide A1-2")
    _press(page, run_link)
    expect(
        page.get_by_role("heading", level=1, name=f"Stain run {repeat['run_id']}")
    ).to_be_visible()
    page.go_back()
    proposal = slide_row.get_by_role("link", name="Start new run for slide A1-2")
    _press(page, proposal)
    dialog = page.get_by_role("dialog", name="New stain run")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    expect(field(dialog, "Stainer")).to_be_focused()
    expect(native_select(field(dialog, "Expected slides"))).to_have_values([str(repeat["pk"])])
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(proposal).to_be_focused()

    slide = Slide.objects.get(pk=repeat["pk"])
    pk = start(actor, slide)
    scan(actor, pk, slide)
    services.end(
        **end_args(
            actor,
            pk,
            control_reference="DEMO-RECHECK",
            positive="acceptable",
            negative="acceptable",
        )
    )
    page.reload()
    expect(slide_row).to_contain_text("DEMO-RECHECK")
    expect(slide_row).to_contain_text("Acceptable")
    disclosure = slide_row.locator("summary")
    _press(page, disclosure, "Space")
    expect(slide_row.get_by_text("Unacceptable", exact=True)).to_be_visible()
    expect(
        slide_row.get_by_role("link", name=f"Run {repeat['run_id']} for slide A1-2")
    ).to_be_visible()
    _phone(page, view, "Case with expanded control history")
    expect(check_queue.get_by_role("checkbox", name="Select slide A1-2")).to_be_visible()
    field(check_queue, "Slide identifier").fill(repeat["identifier"])
    field(check_queue, "Slide identifier").press("Enter")
    expect(page.get_by_text("Slide A1-2 recorded checked.")).to_be_visible()


def test_case_reader_sees_seeded_acceptances_without_run_links(page, view, sign_in_as):
    case = _case("DEMO-REQ-016")
    sign_in_as("pathologist")
    address = reverse("histology:slides", args=[case.pk])
    page.goto(address)
    statuses = page.locator("main .vr-status[data-tone=success]").filter(has_text="Acceptable")
    expect(statuses).to_have_count(3)
    expect(page.locator('main a[href*="/stain-runs/"]')).to_have_count(0)
    _phone(page, view, "Case Slides read-only")
    _press(page, page.get_by_role("link", name="Staining and checking", exact=True).last)
    expect(
        page.get_by_text("Every expected slide of this case is checked.", exact=False)
    ).to_be_visible()
    expect(statuses).to_have_count(3)
    expect(page.locator('main a[href*="/stain-runs/"]')).to_have_count(0)
    expect(page.get_by_role("button", name="Check slide", exact=True)).to_have_count(0)
    _phone(page, view, "Ready case Staining and checking read-only")
