"""A laboratory supervisor adds a stain, changes its note and reads the revisions that change kept;
the list filters by kind. Plus the phone sweep of the stain pages in both themes: no sideways
scroll, no control under 44 px outside running text."""

import re

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_supervisor_keeps_a_stain_and_reads_its_revisions(page: Page, demo, view: View):
    from catalog.models import Stain

    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/reference-data/stains/")
    expect(page.get_by_role("heading", level=1, name="Reference data")).to_be_visible()
    tabs = page.get_by_role("navigation", name="Reference data lists")
    expect(tabs.get_by_role("link", name="Stains")).to_have_attribute("aria-current", "page")

    page.get_by_role("link", name="New stain").first.click()
    field(page, "Name").fill("Congo red")
    field(page, "Code").fill("congo")
    pick(field(page, "Kind"), label="Special stain")
    page.get_by_label("Needs a control slide").check()
    page.get_by_role("button", name="Create stain").click()
    expect(page.get_by_text("Congo red added.")).to_be_visible()
    expect(page.get_by_role("link", name="Revision 1")).to_be_visible()

    page.get_by_role("link", name="Edit stain").click()
    field(page, "Note for staff").fill("Read under polarized light.")
    field(page, "Reason for change").fill("Reading instruction added")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    revisions = page.get_by_role("region", name=re.compile("^Revisions"))
    expect(revisions.get_by_role("link", name="Revision 2")).to_be_visible()
    expect(revisions.get_by_text("Reading instruction added")).to_be_visible()
    stain = Stain.objects.get(code="CONGO")
    assert list(stain.revisions.values_list("sequence", flat=True).order_by("sequence")) == [1, 2]

    # The first revision keeps what it was saved with, and says it is an earlier one.
    revisions.get_by_role("link", name="Revision 1").click()
    expect(page.get_by_role("heading", level=1, name="Congo red, revision 1")).to_be_visible()
    expect(page.get_by_text("Earlier revision").first).to_be_visible()
    expect(page.get_by_text("No note")).to_be_visible()
    expect(page.get_by_text(stain.revisions.get(sequence=1).data_sha256)).to_be_visible()

    # Filtered to immunohistochemistry, the special stain is not listed.
    page.goto("/reference-data/stains/?kind=ihc")
    expect(page.get_by_role("link", name="Ki-67")).to_be_visible()
    expect(page.get_by_role("link", name="Congo red")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_stain_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from catalog.models import Stain

    pas = Stain.objects.get(code="PAS")
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        "/reference-data/stains/",
        f"/reference-data/stains/{pas.pk}/",
        f"/reference-data/stains/{pas.pk}/revisions/1/",
        f"/reference-data/stains/{pas.pk}/edit/",
        "/reference-data/stains/new/",
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
