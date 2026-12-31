"""Links from slides to their images, on the demonstration's synthetic data: an administrator adds
an image system, a histotechnologist links a slide and corrects the link, and the pathologist opens
the image in a new tab; and an accessioner records the number another system gave the case, and
finds the case by it. At phone and desktop widths."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check

from external_systems.models import CaseIdentifier, ExternalSystem, SlideImage
from external_systems.seed import ORDER_NUMBER
from histology.models import Slide

pytestmark = pytest.mark.django_db(transaction=True)

EXTERNAL_SYSTEM_DIALOGS = {
    "external_systems:create",
    "external_systems:edit",
    "external_systems:image-add",
    "external_systems:image-remove",
    "external_systems:identifier-add",
    "external_systems:identifier-remove",
}
SYSTEM = "Invented slide archive"
BASE = "https://slides.example.org/"


def dialog_of(page: Page, title: str):
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def switch_to(page: Page, demo, name: str):
    page.context.clear_cookies()
    sign_in(page, name, demo.password)


def test_a_slide_is_linked_to_its_image_and_opened(page: Page, demo, view: View):
    problems = []
    linked = SlideImage.objects.select_related("slide__part__case").get()
    slide, case = linked.slide, linked.slide.part.case
    # Nothing leaves the test: the image system's page is answered here.
    seen = []

    def answer(route):
        seen.append(route.request.headers)
        route.fulfill(content_type="text/html", body="<title>Invented image</title>")

    page.context.route(f"{BASE}**", answer)

    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("external_systems:list"))
    if view.phone:
        check(page, "external systems", problems)
    page.get_by_role("link", name="New external system").first.click()
    dialog = dialog_of(page, "New external system")
    field(dialog, "Name").fill(SYSTEM)
    field(dialog, "Web address").fill("http://slides.example.org/")
    dialog.get_by_role("button", name="Create external system").click()
    expect(dialog.get_by_text("Start the address with https://")).to_be_visible()
    field(dialog, "Web address").fill(BASE)
    dialog.get_by_role("button", name="Create external system").click()
    expect(page.get_by_text(f"{SYSTEM} added.")).to_be_visible()

    switch_to(page, demo, "demo_histotechnologist")
    images = reverse("external_systems:images", args=[case.pk])
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Slide images").first.click()
    expect(page).to_have_url(re.compile(re.escape(images)))
    open_help(page)
    assert help_id(page) == "external-systems-case-images"
    page.keyboard.press("Escape")
    if view.phone:
        check(page, "slide images", problems)
    # The wrong link is removed with a reason and stays in the history. Then the slide is linked
    # to the image it does have.
    remove = reverse("external_systems:image-remove", args=[case.pk, linked.pk])
    page.locator(f"a[href='{remove}']").click()
    dialog = page.get_by_role("dialog", name=re.compile("^Remove image link"))
    field(dialog, "Reason for removal").fill("Showed another slide")
    dialog.get_by_role("button", name="Remove image link").click()
    history = page.get_by_role("region", name="Image history")
    expect(history.get_by_text("Showed another slide")).to_be_visible()
    add = reverse("external_systems:image-add", args=[case.pk, slide.pk])
    page.locator(f"a[href='{add}']").click()
    dialog = page.get_by_role("dialog", name=re.compile("^Link an image to slide"))
    pick(field(dialog, "External system"), label=SYSTEM)
    field(dialog, "Image address").fill("https://other.example.org/?id=7")
    dialog.get_by_role("button", name="Link image").click()
    expect(dialog.get_by_text(f"own host. It starts with {BASE}")).to_be_visible()
    field(dialog, "Image address").fill(f"{BASE}?id=7")
    dialog.get_by_role("button", name="Link image").click()
    expect(page.get_by_text("Image linked.")).to_be_visible()
    if view.phone:
        check(page, "slide images with a history", problems)

    switch_to(page, demo, "demo_pathologist")
    page.goto(reverse("signout:case", args=[case.pk]))
    link = page.get_by_role("link", name=re.compile(f"^Image in {SYSTEM} of slide"))
    expect(link).to_have_count(1)
    with page.context.expect_page() as opened:
        link.click()
    expect(opened.value).to_have_title("Invented image")
    assert opened.value.url == f"{BASE}?id=7"
    assert "referer" not in seen[0]
    assert opened.value.evaluate("window.opener") is None
    opened.value.close()
    if view.phone:
        check(page, "review page with an image link", problems)
    assert not problems, "\n".join(problems)


def test_a_case_keeps_the_number_another_system_gave_it(page: Page, demo, view: View):
    problems = []
    seeded = CaseIdentifier.objects.select_related("case").get()
    case = seeded.case
    listing = reverse("external_systems:identifiers", args=[case.pk])
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Other system identifiers").first.click()
    expect(page).to_have_url(re.compile(re.escape(listing)))
    open_help(page)
    assert help_id(page) == "external-systems-case-identifiers"
    page.keyboard.press("Escape")
    if view.phone:
        check(page, "other system identifiers", problems)
    page.get_by_role("link", name="Add identifier").first.click()
    dialog = dialog_of(page, "Add an identifier from another system")
    pick(field(dialog, "External system"), label="Demonstration hospital orders")
    # The number the case already has is refused, and what was typed stays.
    value = field(dialog, "Identifier")
    value.fill(seeded.value)
    dialog.get_by_role("button", name="Add identifier").click()
    expect(dialog.get_by_text("The case already has this identifier")).to_be_visible()
    expect(value).to_have_value(seeded.value)
    value.fill("enc 77/B")
    dialog.get_by_role("button", name="Add identifier").click()
    table = page.get_by_role("region", name="Identifiers", exact=True)
    expect(table.get_by_text("enc 77/B", exact=True)).to_be_visible()
    remove = reverse("external_systems:identifier-remove", args=[case.pk, seeded.pk])
    page.locator(f"a[href='{remove}']").click()
    dialog = dialog_of(page, "Remove an identifier from another system")
    field(dialog, "Reason for removal").fill("Another case's order")
    dialog.get_by_role("button", name="Remove identifier").click()
    history = page.get_by_role("region", name="Identifier history")
    expect(history.get_by_text("Another case's order")).to_be_visible()
    expect(page.get_by_text(seeded.value)).to_have_count(0)
    if view.phone:
        check(page, "other system identifiers after a removal", problems)
    assert not problems, "\n".join(problems)
    assert page.console_errors == []


def test_a_case_is_found_by_the_number_another_system_gave_it(page: Page, demo, view: View):
    problems = []
    seeded = CaseIdentifier.objects.select_related("case").get()
    case = seeded.case
    assert (seeded.value, case.submitter_reference) == (ORDER_NUMBER, "DEMO-REQ-003")
    listing = reverse("cases:list")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(listing)
    results = page.get_by_role("main")
    links = results.locator("tbody").get_by_role("link", name=re.compile("^S\\d\\d-"))
    expect(links).not_to_have_count(1)

    def search(text):
        if view.phone:
            page.get_by_role("button", name=re.compile("^Filter and sort")).click()
        box = page.get_by_role("searchbox", name="Search")
        expect(box).to_be_visible()
        expect(box).to_have_attribute("placeholder", re.compile("other system number"))
        box.fill(text)
        page.get_by_role("button", name="Apply", exact=True).click()
        page.wait_for_url(re.compile(r"[?&]q="))

    # Part of the number finds nothing; the whole one, in any capitals, finds the one case.
    search(ORDER_NUMBER[:-2])
    expect(results.get_by_role("link", name=case.number, exact=True)).to_have_count(0)
    search(f" {ORDER_NUMBER.lower()} ")
    found = results.get_by_role("link", name=case.number, exact=True)
    expect(found).to_have_count(1)
    expect(links).to_have_count(1)
    expect(results.locator("tbody").get_by_text(ORDER_NUMBER)).to_have_count(0)
    if view.phone:
        check(page, "cases found by another system's number", problems)
    open_help(page)
    assert help_id(page) == "cases-list"
    page.keyboard.press("Escape")
    found.click()
    expect(page).to_have_url(re.compile(re.escape(reverse("cases:detail", args=[case.pk]))))
    expect(page.get_by_role("heading", level=1, name=case.number)).to_be_visible()
    assert not problems, "\n".join(problems)
    assert page.console_errors == []


def test_every_form_opens_as_a_dialog_and_cancel_returns(page: Page, demo):
    linked = SlideImage.objects.select_related("slide__part__case").get()
    case = linked.slide.part.case
    slide = Slide.objects.filter(part__case=case, images=None).order_by("pk").first()
    sign_in(page, "demo_admin", demo.password)
    listing = reverse("external_systems:list")
    images = reverse("external_systems:images", args=[case.pk])
    identifiers = reverse("external_systems:identifiers", args=[case.pk])
    identifier = CaseIdentifier.objects.get()
    forms = (
        ("create", [], "New external system", "Create external system", listing),
        ("edit", [linked.system_id], "Edit external system", "Save changes", listing),
        ("image-add", [case.pk, slide.pk], None, "Link image", images),
        ("image-remove", [case.pk, linked.pk], None, "Remove image link", images),
        ("identifier-add", [case.pk], None, "Add identifier", identifiers),
        ("identifier-remove", [case.pk, identifier.pk], None, "Remove identifier", identifiers),
    )
    assert {f"external_systems:{name}" for name, *_ in forms} == EXTERNAL_SYSTEM_DIALOGS
    assert ExternalSystem.objects.count() == 2
    for name, args, title, primary, destination in forms:
        path = reverse(f"external_systems:{name}", args=args)
        if title is None:
            page.goto(path)
            title = page.get_by_role("dialog").get_by_role("heading", level=1).inner_text()
        check_direct_form_dialog(page, path, title=title, destination=destination, primary=primary)
    assert page.console_errors == []
