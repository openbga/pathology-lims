"""A laboratory supervisor keeps the reference lists: adds a case type, moves the default priority,
is refused retiring the sex value that means unknown, and retires a procedure; a histotechnologist
reads the lists without the controls to change them. Plus the phone sweep of the reference data
pages in both themes: no sideways scroll, no control under 44 px outside running text."""

import re

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def tab(page: Page, name: str):
    return page.get_by_role("navigation", name="Reference data lists").get_by_role(
        "link", name=name
    )


def test_supervisor_keeps_the_reference_lists(page: Page, demo, view: View):
    from catalog.models import CaseType, Priority, Procedure, SexValue

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/reference-data/case-types/")
    expect(page.get_by_role("heading", level=1, name="Reference data")).to_be_visible()
    expect(tab(page, "Case types")).to_have_attribute("aria-current", "page")

    # A new case type: its code and prefix are saved in capitals.
    page.get_by_role("link", name="New case type").first.click()
    field(page, "Name").fill("Frozen section")
    field(page, "Code").fill("frozen")
    pick(field(page, "Kind"), label="Consultation")
    field(page, "Case number prefix").fill("f")
    page.get_by_role("button", name="Create case type").click()
    expect(page.get_by_text("Frozen section added.")).to_be_visible()
    expect(page.get_by_role("heading", level=1, name="Frozen section")).to_be_visible()
    created = CaseType.objects.get(code="FROZEN")
    assert created.prefix == "F"

    # Rush becomes the default priority; Routine loses the mark.
    page.goto("/reference-data/priorities/")
    expect(tab(page, "Priorities")).to_have_attribute("aria-current", "page")
    page.get_by_role("link", name="Rush", exact=True).click()
    page.get_by_role("link", name="Edit priority").click()
    page.get_by_label("Default for new cases").check()
    field(page, "Reason for change").fill("Most work arrives as rush this season")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(page.get_by_text("Most work arrives as rush this season")).to_be_visible()
    assert Priority.objects.get(is_default=True).code == "RUSH"

    # The value that means unknown cannot be retired; what was typed stays.
    unknown = SexValue.objects.get(means_unknown=True)
    page.goto(f"/reference-data/sex-values/{unknown.pk}/edit/")
    page.get_by_label("Active").uncheck()
    field(page, "Reason for change").fill("Trying to retire it")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text(re.compile("means unknown stays active"))).to_be_visible()
    expect(field(page, "Reason for change")).to_have_value("Trying to retire it")
    assert SexValue.objects.get(pk=unknown.pk).is_active

    # Curettage is retired, and the Active filter hides it.
    page.goto("/reference-data/procedures/")
    page.get_by_role("link", name="Curettage").click()
    page.get_by_role("link", name="Edit procedure").click()
    page.get_by_label("Active").uncheck()
    field(page, "Reason for change").fill("No longer performed by our clients")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(page.get_by_text(re.compile("This procedure is retired"))).to_be_visible()
    assert not Procedure.objects.get(code="CURET").is_active
    page.goto("/reference-data/procedures/?active=yes")
    expect(page.get_by_role("link", name="Punch biopsy")).to_be_visible()
    expect(page.get_by_role("link", name="Curettage")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def test_other_staff_read_the_lists_without_changing_them(page: Page, demo):
    from catalog.models import Fixative

    formalin = Fixative.objects.get(code="NBF")
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/reference-data/fixatives/")
    expect(page.get_by_role("link", name=formalin.name)).to_be_visible()
    expect(page.get_by_role("link", name="New fixative")).to_have_count(0)
    page.get_by_role("link", name=formalin.name).click()
    expect(page.get_by_role("heading", level=1, name=formalin.name)).to_be_visible()
    expect(page.get_by_role("link", name="Edit fixative")).to_have_count(0)
    response = page.goto(f"/reference-data/fixatives/{formalin.pk}/edit/")
    assert response.status == 403


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_reference_data_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from catalog.models import CaseType, Priority

    surgical = CaseType.objects.get(code="SURG")
    routine = Priority.objects.get(code="ROUTINE")
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        "/reference-data/case-types/",
        "/reference-data/procedures/",
        "/reference-data/fixatives/",
        "/reference-data/priorities/",
        "/reference-data/sex-values/",
        f"/reference-data/case-types/{surgical.pk}/",
        f"/reference-data/case-types/{surgical.pk}/edit/",
        "/reference-data/case-types/new/",
        f"/reference-data/priorities/{routine.pk}/edit/",
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
