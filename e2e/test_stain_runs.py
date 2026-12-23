"""Run the seeded repeat workflow and verify the browser's real scan form."""

import re
from urllib.parse import urlsplit

import pytest
from django.db.models import Max
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_processing import assert_empty_scan, assert_phone, enter, use_camera
from test_scan_camera import FEED

from accounts.models import User
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from signout.services import take_case
from stain_runs import selectors, services
from stain_runs.models import Lot, Outcome, Run
from stain_runs.tests.helpers import end_args, scan, start

pytestmark = pytest.mark.django_db(transaction=True)


def _run_url(name, *args):
    return reverse(f"stain_runs:{name}", args=args)


def _seeded_repeat(operator):
    row = selectors.to_repeat(operator).get()
    return row, Slide.objects.select_related("stain_revision", "part").get(pk=row["pk"])


def _repeat_control(operator, slide, reaction):
    run = start(operator, slide)
    scan(operator, run, slide)
    services.end(
        **end_args(
            operator,
            run,
            control_reference="EXAMPLE-REPEAT",
            positive=reaction,
            negative="acceptable",
        )
    )


def test_controls_on_case_review_and_on_a_rejection_open_during_a_repeat(page, view, sign_in_as):
    supervisor = User.objects.get(username="demo_supervisor")
    example, slide = _seeded_repeat(supervisor)
    _repeat_control(supervisor, slide, "unacceptable")
    case_id = slide.part.case_id
    take_case(actor=User.objects.get(username="demo_pathologist"), case_id=case_id, seen=None)
    sign_in_as("pathologist")
    page.goto(reverse("signout:case", args=[case_id]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    parts = page.get_by_role("region", name="Specimen parts", exact=True)
    expect(parts.get_by_text("Checking blocked. The control was not acceptable.")).to_be_visible()
    expect(parts.get_by_text("Control slide reference · EXAMPLE-REPEAT")).to_be_visible()
    expect(parts.locator('a[href^="/stain-runs/"]')).to_have_count(0)
    disclosure = parts.locator("summary").filter(has_text="Other runs")
    disclosure.focus()
    page.keyboard.press("Enter")
    expect(parts.get_by_text(f"Run {example['run_id']}", exact=True)).to_be_visible()
    assert_phone(page, view, "case control history")
    open_help(page)
    assert help_id(page) == "signout-case"
    expect(page.locator("#vr-documentation")).to_contain_text("Other runs")
    page.get_by_role("button", name="Close documentation").click()
    page.get_by_role("link", name="Add a diagnosis", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_text("Positive reaction · Unacceptable").first).to_be_visible()
    expect(dialog.locator('a[href^="/stain-runs/"]')).to_have_count(0)
    assert_phone(page, view, "diagnosis control history")
    dialog.locator("[data-vr-documentation-toggle]").click()
    assert help_id(page) == "signout-diagnosis"
    expect(page.locator("#vr-documentation")).to_contain_text("Checking blocked")
    page.get_by_role("button", name="Close documentation").click()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    page.context.clear_cookies()
    sign_in_as("histotechnologist")
    page.goto(reverse("histology:reject", args=[case_id, slide.pk]))
    expect(page.get_by_text("Checking blocked. The control was not acceptable.")).to_be_visible()
    field(page, "Reason for rejecting").fill("Example fold.")
    page.get_by_role("radio", name="No, do not cut it again").check()
    _repeat_control(supervisor, slide, "acceptable")
    submit = page.get_by_role("button", name="Reject slide", exact=True)
    submit.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("alert")).to_contain_text("Review the slide and its control results")
    expect(page.get_by_text("Positive reaction · Acceptable").first).to_be_visible()
    expect(field(page, "Reason for rejecting")).to_have_value("Example fold.")
    expect(page.get_by_role("radio", name="No, do not cut it again")).to_be_checked()
    slide.refresh_from_db()
    assert slide.rejected_at is None
    assert_phone(page, view, "refused rejection")
    open_help(page)
    assert help_id(page) == "histology-reject"
    expect(page.locator("#vr-documentation")).to_contain_text("Review the updated slide")
    page.get_by_role("button", name="Close documentation").click()
    submit.click()
    expect(page.get_by_text(re.compile("rejected, not cut again[.]"))).to_be_visible()
    slide.refresh_from_db()
    assert slide.rejected_reason == "Example fold." and not slide.to_cut_again
    assert page.console_errors == []


def test_rejection_with_a_changed_control_without_javascript(browser, browser_context_args, demo):
    operator = User.objects.get(username="demo_supervisor")
    _, slide = _seeded_repeat(operator)
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_histotechnologist", demo.password)
        page.goto(reverse("histology:reject", args=[slide.part.case_id, slide.pk]))
        field(page, "Reason for rejecting").fill("Example fold.")
        _repeat_control(operator, slide, "acceptable")
        submit = page.get_by_role("button", name="Reject slide", exact=True)
        submit.click()
        expect(page.get_by_role("alert")).to_contain_text(
            "Review the slide and its control results"
        )
        expect(field(page, "Reason for rejecting")).to_have_value("Example fold.")
        slide.refresh_from_db()
        assert slide.rejected_at is None
        submit.click()
        expect(page.get_by_text(re.compile("rejected, to cut again[.]"))).to_be_visible()
        slide.refresh_from_db()
        assert slide.rejected_reason == "Example fold." and slide.to_cut_again


def test_repeat_review_count_and_close_with_seeded_browser(page, view, sign_in_as):
    page.add_init_script(FEED)
    sign_in_as("histotechnologist")
    operator = User.objects.get(username="demo_histotechnologist")
    example, repeat = _seeded_repeat(operator)
    next_number = Slide.objects.filter(block_id=repeat.block_id).aggregate(Max("number"))
    extras = cut_slides(
        actor=operator,
        case_id=repeat.part.case_id,
        kind="deeper",
        cuts=[Cut(repeat.block_id, next_number["number__max"] + 1, 2)],
        stain=repeat.stain_revision.stain_id,
    )
    candidates = list(selectors.available(operator).filter(pk__in=[s.pk for s in extras]))
    camera_slide, unscanned = candidates

    page.goto(_run_url("runs"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", level=1, name="Stain runs")).to_be_visible()
    assert_phone(page, view, "stain runs")
    page.get_by_role("link", name="Control not acceptable", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Control not acceptable")).to_be_visible()
    assert_phone(page, view, "control not acceptable")
    row = page.get_by_role("row").filter(has_text=example["identifier"])
    expect(row).to_contain_text("Unacceptable")
    proposal = row.get_by_role("link", name=re.compile("^Start new run"))
    if view.phone:
        assert proposal.bounding_box()["height"] >= 44
    proposal.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="New stain run")
    expect(dialog).to_be_visible()
    expected = field(dialog, "Expected slides")
    expect(native_select(expected)).to_have_values([str(repeat.pk)])
    field(dialog, "Stainer").fill("Example browser stainer")
    pick(expected, label=[f"{item.identifier} (demonstration)" for item in candidates])
    dialog.get_by_role("button", name="Review run", exact=True).click()
    expect(dialog.get_by_text("Review expected slides", exact=True)).to_be_visible()
    expect(dialog.locator("li > .vr-id")).to_have_text(
        [example["identifier"], camera_slide.identifier, unscanned.identifier]
    )
    expect(dialog.get_by_text("Is this run fluorescent?", exact=True)).to_have_count(0)
    assert not Run.objects.filter(stainer="Example browser stainer").exists()
    dialog.get_by_role("button", name="Start run", exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=re.compile(r"^Stain run \d+$"))
    ).to_be_visible()
    run = Run.objects.get(stainer="Example browser stainer")
    address = _run_url("workspace", run.pk)
    assert urlsplit(page.url).path == address

    open_help(page)
    assert help_id(page) == "stain-runs-workspace"
    expect(page.locator("#vr-documentation")).to_contain_text("Select for scan")
    page.get_by_role("button", name="Close documentation").click()
    field(page, "Identifier").focus()
    assert_phone(page, view, "stain workspace")
    assert_empty_scan(page)
    enter(page, camera_slide.identifier, "Mismatch")
    expect(page.locator("#scan-result")).to_contain_text(example["identifier"])
    enter(page, "SYNTHETIC-UNKNOWN-SCAN", "No record found")
    assert "SYNTHETIC-UNKNOWN-SCAN" not in page.content()
    enter(page, example["identifier"], "Counted")
    expect(page.locator("#scan-form")).to_contain_text(camera_slide.identifier)
    play = page.get_by_role("link", name=f"Select for scan {example['identifier']}")
    if view.phone:
        assert play.bounding_box()["height"] >= 44
        bar = page.get_by_role("navigation", name="Quick actions").bounding_box()
        scan_button = page.get_by_role("button", name="Scan slide").bounding_box()
        assert scan_button["height"] >= 44 and scan_button["y"] >= bar["y"]
        assert scan_button["x"] >= bar["x"] + bar["width"] / 3
        prior_run = page.get_by_role("table", name="Expected slides").get_by_role(
            "link", name=f"Run {example['run_id']}", exact=True
        )
        assert prior_run.bounding_box()["height"] >= 44
    play.click()
    enter(page, example["identifier"], "Already counted")
    use_camera(page, view, camera_slide.identifier)
    expect(page.locator("#scan-form")).to_contain_text(unscanned.identifier)

    end = page.get_by_role("link", name="End stain run", exact=True)
    end.click()
    dialog = page.get_by_role("dialog", name="End stain run")
    expect(field(dialog, "Control slide reference")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(end).to_be_focused()
    end.click()
    expect(dialog).to_be_visible()
    assert_phone(page, view, "end stain run")
    expect(dialog.get_by_role("rowheader", name=re.compile(unscanned.identifier))).to_be_visible()
    field(dialog, "Control slide reference").fill("BROWSER-CTRL-1")
    pick(field(dialog, "Positive reaction"), value="acceptable")
    pick(field(dialog, "Negative reaction"), value="acceptable")
    dialog.get_by_role("button", name="Review end of run").click()
    expect(dialog.get_by_role("heading", name="Review control result")).to_be_visible()
    expect(dialog.get_by_text("BROWSER-CTRL-1", exact=True)).to_be_visible()
    assert not hasattr(Run.objects.get(pk=run.pk), "result")
    dialog.get_by_role("button", name="End stain run", exact=True).click()
    expect(page.locator(".vr-page-meta").get_by_text("Acceptable", exact=True)).to_be_visible()
    expect(page.get_by_text("2 of 3 counted", exact=True)).to_be_visible()
    expect(page.get_by_text("1 unscanned", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Use camera")).to_have_count(0)
    if view.phone:
        for label in ("Counted", "Unscanned"):
            badge = (
                page.get_by_role("table", name="Expected slides")
                .get_by_text(label, exact=True)
                .first
            )
            assert badge.evaluate("""element => {
                const range = document.createRange();
                range.selectNodeContents(element.lastChild);
                return range.getClientRects().length === 1;
            }""")
    current = selectors.workspace(operator, run_id=run.pk)
    assert current.outcome == Outcome.ACCEPTABLE and current.missing == 1
    assert len(current.attempts) == 5
    assert not selectors.to_repeat(operator).exists()
    page.goto(_run_url("repeat"))
    expect(page.get_by_text("No slides to stain again", exact=True)).to_be_visible()
    assert page.console_errors == []


def test_keyboard_scan_without_javascript(browser, browser_context_args, demo):
    operator = User.objects.get(username="demo_histotechnologist")
    example, slide = _seeded_repeat(operator)
    pk = start(operator, slide)
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_histotechnologist", demo.password)
        page.goto(_run_url("workspace", pk))
        expect(field(page, "Identifier")).to_be_focused()
        field(page, "Identifier").fill(example["identifier"])
        field(page, "Identifier").press("Enter")
        expect(page.locator("#scan-result")).to_contain_text("Counted")
        expect(page.get_by_role("button", name="Use camera")).to_be_hidden()
        expect(page.get_by_role("link", name="End stain run", exact=True)).to_be_focused()
    assert selectors.workspace(operator, run_id=pk).missing == 0


def test_record_correct_and_trace_a_lot(page, view, sign_in_as):
    sign_in_as("histotechnologist")
    operator = User.objects.get(username="demo_histotechnologist")
    example, slide = _seeded_repeat(operator)
    pk = start(operator, slide)
    scan(operator, pk, slide)
    page.goto(_run_url("workspace", pk))
    lots = page.get_by_role("region", name="Lots", exact=True)
    expect(lots.get_by_text("No lots recorded", exact=True)).to_be_visible()
    lots.get_by_role("link", name="Record lot", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Material")).to_be_focused()
    field(dialog, "Material").fill("Example browser antibody")
    field(dialog, "Manufacturer").fill("Example supplier")
    field(dialog, "Lot number").fill("BROWSER-LOT-1")
    assert_phone(page, view, "record lot")
    dialog.get_by_role("button", name="Record lot", exact=True).click()
    # The missing date is refused in place and nothing typed is lost.
    expect(field(dialog, "Lot number")).to_have_value("BROWSER-LOT-1")
    assert not Lot.objects.filter(run_id=pk).exists()
    field(dialog, "Expiry date").fill("2020-01-31")
    field(dialog, "Expiry date").press("Tab")
    dialog.get_by_role("button", name="Record lot", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(lots.get_by_text("Expired before the run", exact=True)).to_be_visible()
    assert_phone(page, view, "run with a lot")

    lots.get_by_role("link", name="Correct lot BROWSER-LOT-1").click()
    field(dialog, "Lot number").fill("DEMO-LOT-DETECT-01")
    field(dialog, "Material").fill("Demo detection kit")
    field(dialog, "Reason").fill("Example wrong label.")
    dialog.get_by_role("button", name="Save correction", exact=True).click()
    expect(dialog).to_be_hidden()
    history = page.get_by_role("region", name="Lot history", exact=True)
    expect(history.get_by_text("Example wrong label.", exact=True)).to_be_visible()
    open_help(page)
    assert help_id(page) == "stain-runs-workspace"
    expect(page.locator("#vr-documentation")).to_contain_text("Record lot")
    page.get_by_role("button", name="Close documentation").click()

    page.context.clear_cookies()
    sign_in_as("supervisor")
    page.goto(_run_url("runs"))
    page.get_by_role("link", name="Lots", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Lots", exact=True)).to_be_visible()
    assert_phone(page, view, "lots")
    page.goto(f"{_run_url('lots')}?q=DETECT-01")
    page.get_by_role("link", name="DEMO-LOT-DETECT-01", exact=True).first.click()
    rows = page.get_by_role("row").filter(has_text=example["identifier"])
    expect(rows.filter(has_text=f"Run {pk}")).to_have_count(1)
    expect(rows.filter(has_text=f"Run {example['run_id']}")).to_have_count(1)
    expect(rows.filter(has_text=f"Run {pk}")).to_contain_text("Expired before the run")
    assert_phone(page, view, "slides of a lot")
    open_help(page)
    assert help_id(page) == "stain-runs-lot"
    page.get_by_role("button", name="Close documentation").click()
    rows.first.get_by_role("link", name=example["identifier"], exact=True).click()
    expect(page.get_by_text("DEMO-LOT-DETECT-01", exact=False).first).to_be_visible()
    assert_phone(page, view, "slide with its lots")
    assert page.console_errors == []
