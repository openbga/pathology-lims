"""Use the actual staff workspaces with the seeded labels and an in-memory video source."""

import base64
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_phone_layout import PHONES, check
from test_scan_camera import FEED

from accounts.models import User
from cases.models import Case
from catalog.models import Stain
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from labels.models import Barcode
from labels.render import _symbol
from stations.models import Inventory, Scan

pytestmark = pytest.mark.django_db(transaction=True)


def example(number):
    return Case.objects.get(is_demonstration=True, submitter_reference=f"DEMO-REQ-{number:03d}")


def at_station(page, view, station, action="Verify identifier"):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    if station != "scan":
        expect(page.locator("main")).to_contain_text("Demonstration record")
    expect(page.get_by_role("button", name=action, exact=True)).to_be_visible()
    if action == "Verify identifier":
        expect(field(page, "Identifier")).to_be_focused()
        expect(page.get_by_role("button", name="Use camera")).to_be_visible()
    if view.phone:
        problems = []
        for phone in PHONES:
            page.set_viewport_size(phone)
            check(page, station, problems)
            primary = page.get_by_role("button", name=action, exact=True).bounding_box()
            bar = page.get_by_role("navigation", name="Quick actions").bounding_box()
            assert primary["y"] >= bar["y"] and primary["width"] >= 44
            assert primary["x"] >= bar["x"] + bar["width"] / 3
        page.set_viewport_size(view.viewport)
        assert not problems, problems
    open_help(page)
    assert help_id(page) == f"stations-{station}"
    if station == "assembly":
        expect(page.locator("#vr-documentation")).to_contain_text("Refresh inventory")
    page.get_by_role("button", name="Close documentation").click()
    if action != "Start inventory":
        field(page, "Identifier").focus()


def enter(page, value, outcome):
    identifier = field(page, "Identifier")
    expect(identifier).to_be_focused()
    token = page.locator("#scan-form [name=token]")
    old = token.input_value()
    identifier.fill(value)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text(outcome)
    expect(token).not_to_have_value(old)
    expect(identifier).to_be_focused()
    expect(identifier).to_have_value("")
    assert not urlsplit(page.url).query


def test_open_a_record_and_verify_all_five_stations(page, sign_in_as, view):
    sign_in_as("supervisor")
    case = example(1)
    direct = example(15)
    first = case.parts.get(sequence=1).blocks.get(number=1)
    cassette = f"{case.number}-A1"
    slide = f"{cassette}-1"
    if view.phone:
        # The menu button can be visible before Bootstrap's deferred script handles clicks.
        page.wait_for_load_state("domcontentloaded")
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
    page.locator("#vr-nav").get_by_role("link", name="Scan", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Scan", exact=True)).to_be_visible()
    expect(field(page, "Identifier")).to_be_focused()
    at_station(page, view, "scan", "Open record")
    enter(page, "EXAMPLE-UNREADABLE", "No record found.")
    assert "EXAMPLE-UNREADABLE" not in page.content()
    field(page, "Identifier").fill(cassette)
    field(page, "Identifier").press("Enter")
    expect(page.locator(f"#block-{first.pk}")).to_be_visible()
    assert urlsplit(page.url).fragment == f"block-{first.pk}"

    page.get_by_role("link", name="Scan at grossing for part A").click()
    at_station(page, view, "grossing")
    enter(page, f"{case.number}-A", "Match")
    expect(page.locator("main").get_by_text("Source verified")).to_be_visible()
    enter(page, f"{case.number}-B1", "Mismatch")
    result = page.locator("#scan-result")
    expect(result).to_contain_text(cassette)
    expect(result).to_contain_text(f"{case.number}-B1")
    at_station(page, view, "grossing")
    enter(page, cassette, "Match")
    expect(page.locator("main").get_by_text("Source verified")).to_be_visible()
    page.get_by_role("link", name="Grossing page").click()

    page.get_by_role("link", name="Scan at embedding for block A1").click()
    at_station(page, view, "embedding")
    enter(page, cassette, "Match")
    page.get_by_role("link", name="Slides page").click()
    page.get_by_role("link", name="Scan at microtomy for block A1").click()
    at_station(page, view, "microtomy")
    enter(page, cassette, "Match")
    enter(page, slide, "Match")
    enter(page, f"{cassette}-2", "Match")
    page.get_by_role("link", name="Slides page").click()

    page.locator("main").get_by_role("link", name="Staining and checking", exact=True).click()
    expect(field(page, "Slide identifier")).to_be_visible()
    page.get_by_role("link", name="Verify identifier for slide A1-2").click()
    at_station(page, view, "staining")
    enter(page, f"{cassette}-2", "Match")
    assert Slide.objects.get(block=first, number=2).checked_at is None
    page.locator("main").get_by_role("link", name="Staining and checking", exact=True).click()

    page.get_by_role("link", name="Case assembly").click()
    at_station(page, view, "assembly", "Start inventory")
    expect(page.get_by_text("2 blocks without slides", exact=False).first).to_be_visible()
    page.get_by_role("button", name="Start inventory", exact=True).click()
    at_station(page, view, "assembly")
    enter(page, slide, "Match")
    expect(page.get_by_text("1 of 2 slides scanned")).to_be_visible()
    enter(page, slide, "Already scanned")
    expect(page.get_by_text("1 missing", exact=True)).to_be_visible()
    enter(page, f"{cassette}-2", "Match")
    expect(page.get_by_text("2 of 2 slides scanned")).to_be_visible()
    expect(page.get_by_text("0 missing", exact=True)).to_be_visible()
    at_station(page, view, "assembly")
    page.get_by_role("button", name="Start new inventory", exact=True).click()
    expect(page.get_by_text("0 of 2 slides scanned")).to_be_visible()
    assert Inventory.objects.filter(case=case).count() == 2

    page.goto(reverse("histology:slides", args=[direct.pk]))
    page.get_by_role("link", name="Scan preparations from part A").click()
    at_station(page, view, "microtomy")
    enter(page, f"{direct.number}-A", "Match")
    enter(page, f"{direct.number}-A-1", "Match")
    page.get_by_role("link", name="Check source again").click()
    expect(page.locator("main").get_by_text("Source verified")).to_have_count(0)
    assert page.console_errors == []


def test_long_slide_lists_keep_the_result_in_view_on_autofocus(page, sign_in_as, view):
    sign_in_as("histotechnologist")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    cut_slides(
        actor=User.objects.get(username="demo_histotechnologist"),
        case_id=case.pk,
        cuts=[Cut(block.pk, 3, 40)],
        kind="level",
        stain=Stain.objects.get(is_default=True).pk,
    )
    cassette = f"{case.number}-A1"
    slides = [f"{cassette}-{number}" for number in range(1, 43)]
    wrong = f"{example(15).number}-A-1"
    result = page.locator("#scan-result")
    identifier = field(page, "Identifier")

    def verify(value, outcome):
        enter(page, value, outcome)
        expect(result).to_be_in_viewport(ratio=1)
        expect(identifier).to_be_in_viewport(ratio=1)
        if outcome != "No record found.":
            expect(result.get_by_text(value, exact=True)).to_be_in_viewport(ratio=1)
        if outcome == "Mismatch":
            expect(result.get_by_text(slides[0], exact=True)).to_be_in_viewport(ratio=1)
            if view.phone:
                problems = []
                check(page, "42 expected slides", problems)
                assert not problems, problems
            expected = page.get_by_role("region", name="Expected slides").locator(".vr-id")
            expect(expected).to_have_text(slides)
            assert expected.first.bounding_box()["y"] > identifier.bounding_box()["y"]
            result.get_by_role("link", name="41 others").click()
            expect(expected.first).to_be_in_viewport()
            expect(expected.last).to_be_visible()
            identifier.focus()

    page.goto(reverse("stations:check", args=[case.pk, "microtomy", "block", block.pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    verify(cassette, "Match")
    verify(wrong, "Mismatch")
    verify("EXAMPLE-UNREADABLE", "No record found.")
    verify(slides[-1], "Match")

    page.goto(reverse("stations:check", args=[case.pk, "assembly", "case", case.pk]))
    page.get_by_role("button", name="Start inventory", exact=True).click()
    verify(wrong, "Mismatch")
    verify(slides[-1], "Match")
    verify(slides[-1], "Already scanned")
    assert page.console_errors == []


def test_scan_printed_symbols_in_the_actual_station_form(page, sign_in_as, view):
    sign_in_as("histotechnologist")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    path = reverse("stations:check", args=[case.pk, "microtomy", "block", block.pk])
    page.add_init_script(FEED)
    response = page.goto(path)
    assert "camera=(self)" in response.headers["permissions-policy"]
    assert page.evaluate("document.featurePolicy.allowsFeature('camera')")
    assert not page.evaluate("document.featurePolicy.allowsFeature('microphone')")
    assert page.evaluate("window.constraints === undefined && window.ZXing === undefined")
    requests = []
    page.on("request", lambda request: requests.append(request))
    for barcode, suffix in [(Barcode.QR, "A1"), (Barcode.CODE128, "A1-1")]:
        identifier = f"{case.number}-{suffix}"
        form = page.locator("#scan-form")
        token = form.locator("[name=token]").input_value()
        csrf = form.locator("[name=csrfmiddlewaretoken]").input_value()
        page.get_by_role("button", name="Use camera").click()
        expect(page.locator("#scan-camera-status")).to_contain_text("Center one complete")
        expect(page.get_by_role("button", name="Stop camera")).to_be_visible()
        svg = base64.b64encode(_symbol(identifier, barcode).svg).decode()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith(path)
        ) as post:
            page.evaluate(
                "args => showLabel(args)", [f"data:image/svg+xml;base64,{svg}", view.phone]
            )
        assert post.value.status == 200
        expect(page.locator("#scan-result")).to_contain_text(identifier)
        expect(field(page, "Identifier")).to_be_focused()
        expect(field(page, "Identifier")).to_have_value("")
        assert parse_qs(post.value.request.post_data, keep_blank_values=True) == {
            "csrfmiddlewaretoken": [csrf],
            "token": [token],
            "identifier": [identifier],
            "location_id": [""],
        }
    assert len([r for r in requests if r.method == "POST"]) == 2
    assert Scan.objects.filter(case=case, station="microtomy", outcome="matched").count() == 2
    assert page.console_errors == []


def test_enter_without_javascript_only_submits_the_scan(browser, browser_context_args, demo):
    case = example(1)
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, "demo_histotechnologist", demo.password)
        page.goto(reverse("stations:check", args=[case.pk, "assembly", "case", case.pk]))
        page.get_by_role("button", name="Start inventory", exact=True).click()
        expect(page.get_by_role("button", name="Use camera")).to_have_count(0)
        enter(page, f"{case.number}-A1-1", "Match")
        enter(page, f"{case.number}-A1-2", "Match")
        expect(page.get_by_text("2 of 2 slides scanned")).to_be_visible()
        assert Inventory.objects.filter(case=case).count() == 1
