"""A laboratory supervisor adds a code system, loads its concepts from a CSV file, corrects a
faulty file, loads a second version that retires a concept, and finds the retired concept in the
code system's concept list. Plus the phone sweep of the code system pages in both themes."""

import pytest
from conftest import View
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def load(page: Page, version: str, path):
    page.get_by_role("link", name="Load concepts").first.click()
    field(page, "Version").fill(version)
    page.locator('input[type="file"][name="file"]').set_input_files(path)
    page.get_by_role("button", name="Load concepts").click()


def test_supervisor_loads_concepts_and_reads_the_retired_one(
    page: Page, demo, view: View, tmp_path
):
    from codes.models import CodeSystem

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/code-systems/")
    expect(page.get_by_role("heading", level=1, name="Code systems")).to_be_visible()
    page.get_by_role("link", name="New code system").first.click()
    field(page, "Name").fill("Invented clinic sites")
    field(page, "Canonical address").fill("urn:example:clinic-sites")
    field(page, "Licence note").fill("The laboratory's own invented codes; no licence needed.")
    page.get_by_role("button", name="Create code system").click()
    expect(page.get_by_text("Invented clinic sites added.")).to_be_visible()

    load(page, "1", write(tmp_path, "faulty.csv", "code,display\nCS-1,\n"))
    expect(page.get_by_text("Line 2: no display text.")).to_be_visible()

    nav = page.get_by_role("navigation", name="Breadcrumb")
    nav.get_by_role("link", name="Invented clinic sites").click()
    first = "code,display\nCS-1,Invented site one\nCS-2,Invented site two\n"
    load(page, "1", write(tmp_path, "sites-1.csv", first))
    expect(page.get_by_text("Load 1 recorded: 2 added")).to_be_visible()

    load(page, "2", write(tmp_path, "sites-2.csv", "code,display\nCS-1,Invented site one\n"))
    expect(
        page.get_by_text("Load 2 recorded: 0 added, 0 changed, 0 restored, 1 retired.")
    ).to_be_visible()
    loads = page.get_by_role("region", name="Loads")
    expect(loads.get_by_text("sites-2.csv")).to_be_visible()

    system = CodeSystem.objects.get(address="urn:example:clinic-sites")
    assert system.version == "2"
    page.goto(f"/code-systems/{system.pk}/concepts/?active=no")
    expect(page.get_by_text("CS-2")).to_be_visible()
    expect(page.get_by_text("CS-1", exact=True)).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_code_system_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from codes.models import CodeSystem

    system = CodeSystem.objects.get(address="https://pathlab.example.invalid/codes/demo-sites")
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        "/code-systems/",
        "/code-systems/new/",
        f"/code-systems/{system.pk}/",
        f"/code-systems/{system.pk}/edit/",
        f"/code-systems/{system.pk}/load/",
        f"/code-systems/{system.pk}/concepts/",
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
