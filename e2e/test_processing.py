"""Run real keyboard and on-device barcode scans in the seeded processing workspace."""

import base64
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import NARROW
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_phone_layout import PHONES, check
from test_scan_camera import FEED

from accounts.models import User
from cases.seed import demo_cases
from custody.models import Location
from histology.services import withdraw_block
from labels.models import Barcode
from labels.render import _symbol
from processing import services
from processing.models import Embedding, Run
from processing.selectors import available, review, workspace

pytestmark = pytest.mark.django_db(transaction=True)


def assert_phone(page, view, name):
    if view.phone:
        problems = []
        for phone in PHONES:
            page.set_viewport_size(phone)
            check(page, name, problems)
        page.set_viewport_size(view.viewport)
        assert not problems, problems


def assert_empty_scan(page):
    identifier = field(page, "Identifier")
    expect(identifier).to_be_focused()
    expect(identifier).to_have_value("")
    expect(native_select(field(page, "Verify at location"))).to_have_value("")


def enter(page, identifier, result):
    field(page, "Identifier").fill(identifier)
    field(page, "Identifier").press("Enter")
    expect(page.locator("#scan-result")).to_contain_text(result)
    assert_empty_scan(page)


def use_camera(page, view, identifier):
    form = page.locator("#scan-form")
    evidence = {
        name: [form.locator(f"[name={name}]").input_value()]
        for name in ("csrfmiddlewaretoken", "token", "expected_id")
    }
    page.get_by_role("button", name="Use camera").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#scan-camera-status")).to_contain_text("Center one complete")
    svg = base64.b64encode(_symbol(identifier, Barcode.QR).svg).decode()
    endpoint = urlsplit(page.url).path
    with page.expect_response(
        lambda response: (
            response.request.method == "POST" and urlsplit(response.url).path == endpoint
        )
    ) as post:
        page.evaluate("args => showLabel(args)", [f"data:image/svg+xml;base64,{svg}", view.phone])
    assert post.value.status == 200
    assert parse_qs(post.value.request.post_data, keep_blank_values=True) == {
        **evidence,
        "identifier": [identifier],
        "location_id": [""],
    }
    expect(page.locator("#scan-result")).to_contain_text("Counted")
    expect(page.locator("#scan-result")).to_contain_text(identifier)
    assert_empty_scan(page)


def close_embedding_dialog(page, dialog, destination, *, return_link=None):
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    with page.expect_response(
        lambda response: (
            response.request.method == "GET" and urlsplit(response.url).path == destination
        )
    ):
        if return_link:
            dialog.get_by_role("link", name=return_link, exact=True).click()
        else:
            page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_review_scan_end_and_embed(page, sign_in_as, view):
    page.add_init_script(FEED)
    sign_in_as("histotechnologist")
    actor = User.objects.get(username="demo_histotechnologist")
    cases = demo_cases(["DEMO-REQ-001", "DEMO-REQ-012"])
    primary = cases["DEMO-REQ-001"]
    secondary = cases["DEMO-REQ-012"]
    options = available(actor)
    expected = list(options.filter(part__case=primary)[:2]) + [
        options.filter(part__case=secondary).first()
    ]
    roster = list(options.filter(pk__in=[block.pk for block in expected]))
    first, second, missing = roster
    list_url = reverse("processing:runs")
    page.goto(list_url)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", level=1, name="Processing runs")).to_be_visible()
    assert_phone(page, view, "processing runs")
    page.get_by_role("link", name="New processing run", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Processor").fill("Example browser processor")
    field(dialog, "Program").fill("Example browser program")
    pick(
        field(dialog, "Expected cassettes"),
        label=[f"{block.identifier} (demonstration)" for block in roster],
    )
    dialog.get_by_role("button", name="Review run", exact=True).click()
    expect(dialog.get_by_text("Review expected cassettes", exact=True)).to_be_visible()
    planned = dialog.locator("li > .vr-id")
    expect(planned).to_have_text([block.identifier for block in roster])
    assert not Run.objects.filter(processor="Example browser processor").exists()
    dialog.get_by_role("button", name="Change selection", exact=True).click()
    expect(field(dialog, "Processor")).to_have_value("Example browser processor")
    expect(native_select(field(dialog, "Expected cassettes"))).to_have_values(
        [str(block.pk) for block in roster]
    )
    dialog.get_by_role("button", name="Review run", exact=True).click()
    dialog.get_by_role("button", name="Start run", exact=True).click()

    expect(
        page.get_by_role("heading", level=1, name=re.compile(r"^Processing run \d+$"))
    ).to_be_visible()
    run = Run.objects.get(processor="Example browser processor")
    address = reverse("processing:workspace", args=[run.pk])
    assert urlsplit(page.url).path == address
    expect(page.locator("#scan-form")).to_contain_text(first.identifier)
    open_help(page)
    assert help_id(page) == "processing-workspace"
    expect(page.locator("#vr-documentation")).to_contain_text("The location choice is optional")
    page.get_by_role("button", name="Close documentation").click()
    field(page, "Identifier").focus()
    assert_phone(page, view, "processing workspace")
    assert_empty_scan(page)
    enter(page, second.identifier, "Mismatch")
    expect(page.locator("#scan-result")).to_contain_text(first.identifier)
    expect(page.locator("#scan-result")).to_contain_text(second.identifier)
    enter(page, "SYNTHETIC-UNKNOWN-SCAN", "No record found")
    assert "SYNTHETIC-UNKNOWN-SCAN" not in page.content()

    place = Location.objects.get(code="DEMO-GROSS")
    pick(field(page, "Verify at location"), value=str(place.pk))
    enter(page, first.identifier, "Verified at")
    expect(page.locator("#scan-form")).to_contain_text(second.identifier)

    page.get_by_role("link", name=f"Select for scan {first.identifier}").click()
    expect(page.locator("#scan-form")).to_contain_text("Already counted")
    assert_empty_scan(page)
    enter(page, first.identifier, "Already counted")
    expect(page.locator("#scan-form")).to_contain_text(second.identifier)
    use_camera(page, view, second.identifier)
    expect(page.locator("#scan-form")).to_contain_text(missing.identifier)

    page.get_by_role("link", name="End processing run", exact=True).click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Missing cassettes", exact=True)).to_be_visible()
    expect(dialog.get_by_role("rowheader", name=missing.identifier, exact=False)).to_be_visible()
    assert_phone(page, view, "end processing run review")
    dialog.get_by_role("button", name="End processing run", exact=True).click()
    expect(page.locator(".vr-page-meta").get_by_text("Ended", exact=True)).to_be_visible()
    expect(page.locator("#scan-form")).to_have_count(0)
    expect(page.get_by_text("2 of 3 counted", exact=True)).to_be_visible()
    expect(page.get_by_text("1 missing", exact=True)).to_be_visible()

    assert workspace(actor, run_id=run.pk).ended_at
    if view.phone:
        badge = (
            page.get_by_role("table", name="Expected cassettes")
            .get_by_text("Counted", exact=True)
            .first
        )
        assert badge.evaluate(
            """badge => {
                const walker = document.createTreeWalker(badge, NodeFilter.SHOW_TEXT);
                while (walker.nextNode()) {
                    if (walker.currentNode.textContent.trim() === "Counted") {
                        const label = document.createRange();
                        label.selectNodeContents(walker.currentNode);
                        return label.getClientRects().length === 1;
                    }
                }
                return false;
            }"""
        )
    page.goto(reverse("histology:slides", args=[missing.part.case_id]))
    process_link = page.get_by_role(
        "link", name=f"Processing and embedding for block {missing.part.designator}{missing.number}"
    )
    if view.phone:
        assert process_link.bounding_box()["height"] >= 44
    process_link.click()
    block_row = page.locator(f"#processing-block-{missing.pk}")
    expect(block_row).to_be_visible()
    block_row.get_by_role("link", name="Record embedding", exact=False).click()
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-vr-form-page]")).to_be_visible()
    expect(dialog.locator(".vr-id")).to_have_text(missing.identifier)
    dialog.get_by_role("button", name="Record embedding", exact=True).click()
    expect(dialog.get_by_text("Embedding recorded", exact=True)).to_be_visible()
    assert Embedding.objects.filter(block_id=missing.pk, actor=actor).exists()
    if view.phone:
        assert (
            dialog.get_by_role("link", name="Go to Case", exact=True).bounding_box()["height"] >= 44
        )
    close_embedding_dialog(
        page,
        dialog,
        reverse("cases:detail", args=[missing.part.case_id]),
        return_link="Go to Case" if view.theme == "light" else None,
    )
    expect(
        block_row.get_by_text(f"Recorded by {actor.get_full_name()}", exact=False)
    ).to_be_visible()
    expect(block_row).to_be_focused()
    assert page.console_errors == []


def test_keyboard_scan_without_javascript(browser, browser_context_args, demo):
    run = Run.objects.get(processor="Demo processor B")
    actor = User.objects.get(username="demo_histotechnologist")
    scan = next(row for row in workspace(actor, run_id=run.pk).rows if row.scan_id is None)
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_histotechnologist", demo.password)
        page.goto(reverse("processing:workspace", args=[run.pk]))
        expect(field(page, "Identifier")).to_be_focused()
        field(page, "Identifier").fill(scan.item.identifier)
        field(page, "Identifier").press("Enter")
        expect(page.locator("#scan-result")).to_contain_text("Counted")
        expect(page.get_by_text("All expected cassettes counted", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="End processing run", exact=True)).to_have_class(
            "btn btn-primary"
        )
        expect(page.get_by_role("button", name="Use camera")).to_be_hidden()
        page.get_by_role("link", name=f"Record embedding for {scan.item.identifier}").click()
        page.get_by_role("button", name="Record embedding", exact=True).click()
        expect(page.get_by_text("Embedding recorded", exact=True)).to_be_visible()
        page.get_by_role("link", name="Go to Processing run", exact=True).click()
        expect(
            page.get_by_role("heading", level=1, name=f"Processing run {run.pk}")
        ).to_be_visible()
        saved = page.locator(f"#expected-cassette-{scan.expected_id}")
        expect(saved).to_contain_text(f"Recorded by {actor.get_full_name()}")
    assert workspace(actor, run_id=run.pk).missing == 0


def test_escape_after_embedding_refreshes_the_selected_cassette_for_scanning(page, sign_in_as):
    page.set_viewport_size(NARROW)
    sign_in_as("histotechnologist")
    actor = User.objects.get(username="demo_histotechnologist")
    example = demo_cases(["DEMO-REQ-001"])["DEMO-REQ-001"]
    blocks = list(available(actor).filter(part__case=example, part__sequence=2)[:2])
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [block.pk for block in blocks],
    }
    pk = services.start(actor=actor, token=review(actor, **fields).token, **fields)
    first, selected = workspace(actor, run_id=pk).rows
    address = reverse("processing:workspace", args=[pk], query={"cassette": selected.expected_id})
    page.goto(address)
    expect(page.locator("#scan-form")).to_contain_text(selected.item.identifier)
    previous_token = page.locator("#scan-form [name=token]").input_value()
    page.get_by_role("link", name=f"Record embedding for {selected.item.identifier}").click()
    dialog = page.get_by_role("dialog", name="Record embedding")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Record embedding", exact=True).click()
    expect(dialog.get_by_text("Embedding recorded", exact=True)).to_be_visible()
    close_embedding_dialog(page, dialog, reverse("processing:workspace", args=[pk]))
    expect(page.locator("#scan-form")).to_contain_text(selected.item.identifier)
    expect(page.locator("#scan-form [name=token]")).not_to_have_value(previous_token)
    assert_empty_scan(page)
    expect(field(page, "Identifier")).to_be_enabled()
    enter(page, selected.item.identifier, "Counted")
    expect(page.locator("#scan-form")).to_contain_text(first.item.identifier)
    settled = workspace(actor, run_id=pk)
    assert settled.counted == 1
    assert settled.attempts[0].outcome == "matched"
    assert settled.rows[1].embedded_by == actor.get_full_name()
    field(page, "Identifier").fill(first.item.identifier)
    field(page, "Identifier").press("Enter")
    expect(page.get_by_text("All expected cassettes counted", exact=True)).to_be_visible()
    end = page.get_by_role("link", name="End processing run", exact=True)
    expect(end).to_be_visible()
    action = end.bounding_box()
    bar = page.get_by_role("navigation", name="Quick actions").bounding_box()
    assert action["height"] >= 44 and action["y"] >= bar["y"]
    assert action["x"] >= bar["x"] + bar["width"] / 3

    # This workspace was drawn by a scan POST. Closing the saved form must issue a new GET
    # instead of asking the browser to reload (and resubmit) the old scan.
    page.get_by_role("link", name=f"Record embedding for {first.item.identifier}").click()
    dialog.get_by_role("button", name="Record embedding", exact=True).click()
    expect(dialog.get_by_text("Embedding recorded", exact=True)).to_be_visible()
    close_embedding_dialog(page, dialog, reverse("processing:workspace", args=[pk]))
    expect(page.locator("#scan-form")).to_have_count(0)
    expect(page.locator(f"#expected-cassette-{first.expected_id}")).to_be_focused()
    assert len(workspace(actor, run_id=pk).attempts) == 2
    assert page.console_errors == []


def test_escape_refreshes_case_when_embedding_became_unavailable(page, sign_in_as):
    sign_in_as("histotechnologist")
    actor = User.objects.get(username="demo_histotechnologist")
    supervisor = User.objects.get(username="demo_supervisor")
    example = demo_cases(["DEMO-REQ-001"])["DEMO-REQ-001"]
    block = available(actor).filter(part__case=example, part__sequence=2).last()
    fragment = f"processing-block-{block.pk}"
    page.goto(reverse("cases:detail", args=[example.pk], fragment=fragment))
    row = page.locator(f"#{fragment}")
    row.get_by_role("link", name=f"Record embedding for {block.identifier}").click()
    dialog = page.get_by_role("dialog", name="Record embedding")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Record embedding", exact=True)).to_be_enabled()
    withdraw_block(
        actor=supervisor,
        case_id=example.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Synthetic correction",
    )
    dialog.get_by_role("button", name="Record embedding", exact=True).click()
    expect(dialog.get_by_text("Embedding unavailable", exact=True)).to_be_visible()
    close_embedding_dialog(page, dialog, reverse("cases:detail", args=[example.pk]))
    expect(row).to_be_focused()
    expect(row.get_by_text("Withdrawn", exact=True)).to_be_visible()
    expect(row.get_by_role("link", name="Record embedding", exact=False)).to_have_count(0)
    assert not Embedding.objects.filter(block_id=block.pk).exists()
    assert page.console_errors == []
