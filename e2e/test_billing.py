"""Bill-to and coverage details on the demonstration's synthetic cases: Billing opens a case without
a bill-to party from its dashboard and records one without seeing patient information, an
administrator who may see it changes a member number with a reason, and a pathologist reads only
whether details exist. Plus the phone sweep of the page and the case page, in both themes."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check

from billing.models import BillingDetails
from billing.seed import CLIENT_CASE, PAYER_CASE
from cases.seed import demo_cases

pytestmark = pytest.mark.django_db(transaction=True)


def test_billing_records_who_to_bill_from_its_dashboard(page: Page, demo, view: View):
    sign_in(page, "demo_billing", demo.password)
    page.goto(reverse("dashboard"))
    page.get_by_role("link", name=re.compile(r"^Cases without a bill-to party")).first.click()
    expect(page).to_have_url(re.compile(r"bill_to=none"))
    page.locator("a.vr-row-link").first.click()
    billing = page.get_by_role("region", name="Bill-to and coverage")
    expect(billing.get_by_text("No bill-to or coverage details recorded.")).to_be_visible()
    billing.get_by_role("link", name="Record details").click()
    expect(
        page.get_by_role("heading", level=1, name=re.compile("^Bill-to and coverage"))
    ).to_be_visible()
    expect(page.get_by_text("they need Can view patient information", exact=False)).to_be_visible()
    expect(page.get_by_label("Member number")).to_have_count(0)
    open_help(page)
    assert help_id(page) == "billing-details"
    page.keyboard.press("Escape")
    page.get_by_role("radio", name="Patient", exact=True).check()
    page.get_by_role("button", name="Save details").click()
    expect(page.get_by_text("Bill-to and coverage details saved.")).to_be_visible()
    billing = page.get_by_role("region", name="Bill-to and coverage")
    expect(billing.get_by_text("Patient", exact=True)).to_be_visible()
    expect(billing.get_by_role("link", name="Change details")).to_be_visible()


def test_an_administrator_changes_a_member_number_with_a_reason(page: Page, demo):
    case = demo_cases([PAYER_CASE])[PAYER_CASE]
    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    billing = page.get_by_role("region", name="Bill-to and coverage")
    expect(billing.get_by_text("Example Health Plan (demonstration)")).to_be_visible()
    expect(billing.get_by_text("DEMO-MBR-0009")).to_have_count(0)
    billing.get_by_role("link", name="Change details").click()
    member = field(page, "Member number").first
    expect(member).to_have_value("DEMO-MBR-0009")
    member.fill("DEMO-MBR-0010")
    field(page, "Reason for change").fill("New synthetic member card")
    page.get_by_role("button", name="Save details").click()
    expect(page.get_by_text("Bill-to and coverage details saved.")).to_be_visible()
    assert BillingDetails.objects.get(case=case).member_number == "DEMO-MBR-0010"
    page.goto(reverse("billing:details", args=[case.pk]))
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Details changed")).to_be_visible()
    expect(history.get_by_text("New synthetic member card")).to_be_visible()


def test_a_pathologist_reads_only_whether_details_exist(page: Page, demo):
    case = demo_cases([PAYER_CASE])[PAYER_CASE]
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    billing = page.get_by_role("region", name="Bill-to and coverage")
    expect(billing.get_by_text("Recorded", exact=True)).to_be_visible()
    expect(billing.get_by_text("Example Health Plan (demonstration)")).to_have_count(0)
    expect(billing.get_by_role("link", name="Change details")).to_have_count(0)


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_billing_pages_fit_a_phone(page: Page, demo, phone, scheme):
    cases = demo_cases([PAYER_CASE, CLIENT_CASE])
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_admin", demo.password)
    for url in (
        reverse("billing:details", args=[cases[PAYER_CASE].pk]),
        reverse("billing:details", args=[cases[CLIENT_CASE].pk]),
        reverse("cases:detail", args=[cases[PAYER_CASE].pk]),
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
