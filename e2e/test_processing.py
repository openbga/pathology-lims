"""Run real keyboard and on-device barcode scans in the seeded processing workspace."""

import base64
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_phone_layout import PHONES, check
from test_scan_camera import FEED

from accounts.models import User
from cases.seed import demo_cases
from custody.models import Location
from labels.models import Barcode
from labels.render import _symbol
from processing.models import Embedding, Run
from processing.selectors import available, workspace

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
    page.goto(reverse("histology:slides", args=[missing.part.case_id]))
    page.get_by_role(
        "link", name=f"Processing and embedding for block {missing.part.designator}{missing.number}"
    ).click()
    block_row = page.locator(f"#processing-block-{missing.pk}")
    expect(block_row).to_be_visible()
    block_row.get_by_role("link", name="Record embedding", exact=False).click()
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-vr-form-page]")).to_be_visible()
    expect(dialog.locator(".vr-id")).to_have_text(missing.identifier)
    dialog.get_by_role("button", name="Record embedding", exact=True).click()
    expect(dialog.get_by_text("Embedding recorded", exact=True)).to_be_visible()
    assert Embedding.objects.filter(block_id=missing.pk, actor=actor).exists()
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
        expect(page.get_by_role("button", name="Use camera")).to_be_hidden()
    assert workspace(actor, run_id=run.pk).missing == 0
