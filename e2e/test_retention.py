"""Retention rules and holds on the demonstration's synthetic laboratory: a laboratory supervisor
changes a rule with a reason and reads it in the history, reads a case's retain-until dates,
releases the case's hold and places another, and adds a rule for clinical specimens that moves the
dates on a clinical case. Plus the phone sweep of the rule and hold pages and the case pages, in
both themes."""

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import check_direct_form_dialog, field, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check

from cases.seed import demo_cases
from clinical.seed import CASE as CLINICAL
from retention.dates import add_period
from retention.seed import HELD

pytestmark = pytest.mark.django_db(transaction=True)

RETENTION_DIALOGS = {
    "retention:rule-create",
    "retention:rule-edit",
    "retention:hold-place",
    "retention:hold-release",
}


def test_supervisor_changes_a_rule_and_releases_and_places_a_hold(page: Page, demo, view: View):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("retention:rules"))
    expect(page.get_by_role("heading", level=1, name="Retention rules")).to_be_visible()
    expect(page.get_by_text("Demonstration values", exact=True)).to_be_visible()
    rules = page.get_by_role("region", name="Rules")
    rules.get_by_role("link", name="Edit the rule for requisitions: 2 years from receipt").click()
    field(page, "Period").fill("3")
    field(page, "Reason for change").fill("Longer period agreed with the synthetic clinics")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(rules.get_by_text("3 years from receipt in the laboratory")).to_be_visible()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Rule changed: Requisitions")).to_be_visible()
    expect(history.get_by_text("Longer period agreed with the synthetic clinics")).to_be_visible()

    case = demo_cases([HELD])[HELD]
    received = timezone.localdate(case.received_at)
    page.goto(reverse("cases:detail", args=[case.pk]))
    retention = page.get_by_role("region", name="Retention")
    expect(retention.get_by_text("On retention hold")).to_be_visible()
    requisition = retention.get_by_role("row").filter(has_text="Requisition").first
    expect(requisition).to_contain_text(add_period(received, 3, "years").isoformat())
    expect(requisition).to_contain_text("3 years from receipt in the laboratory")
    expect(retention.get_by_role("row").filter(has_text="Residual tissue").first).to_contain_text(
        "After the first signed report"
    )

    retention.get_by_role("link", name="Release retention hold").click()
    field(page, "Reason for release").fill("Records request closed")
    page.get_by_role("button", name="Release retention hold").click()
    retention = page.get_by_role("region", name="Retention")
    expect(retention.get_by_text("Released holds")).to_be_visible()
    expect(retention.get_by_text("Records request closed", exact=False)).to_be_visible()
    expect(retention.get_by_text("On retention hold")).to_have_count(0)

    retention.get_by_role("link", name="Place retention hold").click()
    field(page, "Reason").fill("Second synthetic records request")
    page.get_by_role("button", name="Place retention hold").click()
    retention = page.get_by_role("region", name="Retention")
    expect(retention.get_by_text("On retention hold")).to_be_visible()
    expect(retention.get_by_text("Second synthetic records request", exact=False)).to_be_visible()


def test_a_rule_for_clinical_specimens_dates_the_specimens_of_a_clinical_case(page: Page, demo):
    case = demo_cases([CLINICAL])[CLINICAL]
    received = timezone.localdate(case.received_at)
    parts = [part.label for part in case.parts.order_by("sequence")]
    sign_in(page, "demo_supervisor", demo.password)

    def expect_dates(day, basis):
        page.goto(reverse("cases:detail", args=[case.pk]))
        retention = page.get_by_role("region", name="Retention")
        specimens = retention.get_by_role("row").filter(has_text="Clinical specimen")
        expect(specimens).to_have_count(len(parts))
        for row, label in zip(specimens.all(), parts, strict=True):
            expect(row).to_contain_text(label)
            expect(row).to_contain_text(day.isoformat())
            expect(row).to_contain_text(basis)

    expect_dates(add_period(received, 7, "days"), "7 days from receipt in the laboratory")
    page.goto(reverse("retention:rules"))
    page.get_by_role("link", name="New rule").click()
    field(page, "Item type").select_option(label="Clinical specimens")
    field(page, "Period").fill("2")
    page.get_by_role("radio", name="Months", exact=True).check()
    page.get_by_role("radio", name="Collection", exact=True).check()
    field(page, "Source").fill("Synthetic laboratory policy")
    page.get_by_role("button", name="Create rule").click()
    expect(page.get_by_text("Rule added for clinical specimens.")).to_be_visible()
    expect_dates(add_period(case.collected_on, 2, "months"), "2 months from collection")


def test_a_pathologist_reads_the_dates_but_cannot_hold(page: Page, demo):
    sign_in(page, "demo_pathologist", demo.password)
    case = demo_cases([HELD])[HELD]
    page.goto(reverse("cases:detail", args=[case.pk]))
    retention = page.get_by_role("region", name="Retention")
    expect(retention.get_by_text("On retention hold")).to_be_visible()
    expect(retention.get_by_role("link", name="Release retention hold")).to_have_count(0)
    page.goto(reverse("retention:rules"))
    expect(page.get_by_role("heading", level=1, name="Retention rules")).to_be_visible()
    expect(page.get_by_role("link", name="New rule")).to_have_count(0)
    open_help(page)
    assert help_id(page) == "retention-rules"


def test_every_retention_form_opens_as_a_dialog_and_cancel_leaves_it(page: Page, demo):
    from retention.models import RetentionRule

    rule = RetentionRule.objects.get(item_type="requisition", is_active=True)
    held, free = (demo_cases([ref])[ref] for ref in (HELD, CLINICAL))
    sign_in(page, "demo_supervisor", demo.password)
    rules = reverse("retention:rules")
    hold, release = "Place retention hold", "Release retention hold"
    forms = (
        ("rule-create", [], "New retention rule", "Create rule", rules),
        ("rule-edit", [rule.pk], "Edit the rule for requisitions", "Save changes", rules),
        ("hold-place", [free.pk], hold, hold, reverse("cases:detail", args=[free.pk])),
        ("hold-release", [held.pk], release, release, reverse("cases:detail", args=[held.pk])),
    )
    assert {f"retention:{name}" for name, *_ in forms} == RETENTION_DIALOGS
    for name, args, title, primary, destination in forms:
        path = reverse(f"retention:{name}", args=args)
        check_direct_form_dialog(page, path, title=title, destination=destination, primary=primary)
    assert page.console_errors == []


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_retention_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from retention.models import RetentionRule

    rule = RetentionRule.objects.order_by("pk").first()
    case = demo_cases([HELD])[HELD]
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    for url in (
        reverse("retention:rules"),
        reverse("retention:rule-create"),
        reverse("retention:rule-edit", args=[rule.pk]),
        reverse("cases:detail", args=[case.pk]),
        reverse("cases:detail", args=[demo_cases([CLINICAL])[CLINICAL].pk]),
        reverse("retention:hold-release", args=[case.pk]),
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
