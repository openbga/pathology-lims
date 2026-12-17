"""The case's pathologist finds an uncoded diagnosis, codes it from the case's Coding page and
removes a site code chosen in error, with a reason; a histotechnologist sees the site codes but
not the diagnosis. Plus the phone sweep of the coding pages in both themes. Synthetic data only."""

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

CONCEPT = "DS-004 · Skin, lower limb (demonstration) (Demonstration site codes)"


def demo_case():
    from cases.models import Case

    return Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-003")


def test_pathologist_codes_a_diagnosis_and_removes_a_site_code(page: Page, demo, view: View):
    from codes.models import CodedValue

    case = demo_case()
    sign_in(page, "demo_pathologist", demo.password)
    page.goto("/coding/uncoded/")
    expect(page.get_by_role("heading", level=1, name="Uncoded diagnoses")).to_be_visible()
    page.get_by_role("link", name=case.number).click()
    expect(page.get_by_role("heading", level=1, name=f"Coding of {case.number}")).to_be_visible()
    expect(page.get_by_text("Skin, trunk (demonstration)")).to_be_visible()

    page.get_by_role("link", name="Code the diagnosis").first.click()
    pick(field(page, "Concept"), label=CONCEPT)
    page.get_by_role("button", name="Add code").click()
    expect(page.get_by_text("DS-004 Skin, lower limb (demonstration) added.")).to_be_visible()
    value = CodedValue.objects.get(case=case, diagnosis__isnull=False)
    assert (value.code, value.diagnosis_revision, value.version) == ("DS-004", 1, "demo-2")

    page.get_by_role("link", name="Remove DS-002 from part A site").click()
    page.get_by_role("button", name="Remove DS-002").click()
    expect(
        page.get_by_text("A reason is required").or_(page.get_by_text("This field is required"))
    ).to_be_visible()
    field(page, "Reason for removal").fill("Chosen in error for the demonstration")
    page.get_by_role("button", name="Remove DS-002").click()
    history = page.get_by_role("region", name="Code history")
    expect(history.get_by_text("DS-002 removed from part A site")).to_be_visible()
    expect(history.get_by_text("Chosen in error for the demonstration")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    page.goto("/coding/uncoded/")
    expect(page.get_by_role("link", name=case.number)).to_have_count(0)


def test_histotechnologist_sees_site_codes_only(page: Page, demo):
    case = demo_case()
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(f"/cases/{case.pk}/")
    page.get_by_role("link", name="Coding").click()
    expect(page.get_by_text("Skin, trunk (demonstration)")).to_be_visible()
    expect(page.get_by_text("Demonstration diagnosis.")).to_have_count(0)
    expect(page.get_by_role("link", name="Code the site")).to_have_count(0)


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_coding_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from codes.models import CodedValue
    from signout.models import Diagnosis

    case = demo_case()
    part = case.parts.order_by("sequence").first()
    draft = Diagnosis.objects.get(case=case)
    value = CodedValue.objects.get(case=case)
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_pathologist", demo.password)
    for url in (
        "/coding/uncoded/",
        f"/coding/cases/{case.pk}/",
        f"/coding/cases/{case.pk}/parts/{part.pk}/add/",
        f"/coding/cases/{case.pk}/diagnoses/{draft.pk}/add/",
        f"/coding/cases/{case.pk}/codes/{value.pk}/remove/",
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
