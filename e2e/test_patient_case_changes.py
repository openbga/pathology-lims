"""A charge line that Billing adds to a demonstration case and a retention hold that a supervisor
places on it are both in the patient's activity report. So is an export of the line, which the list
for the whole laboratory shows with its number of cases."""

import re

import pytest
from conftest import View
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, pick, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_panel_spacing import CHECK
from test_phone_layout import check

from billing.models import ChargeExport, ChargeLine
from billing.seed import CHARGED_CASES
from cases.seed import demo_cases

pytestmark = pytest.mark.django_db(transaction=True)
CODE = "DEMO-EXTRA"
LINE_REASON = "Second synthetic handling step"
HOLD_REASON = "Synthetic records request"


def test_a_reviewer_finds_a_charge_line_and_a_hold_in_the_patients_report(
    page: Page, demo, view: View
):
    case = demo_cases(CHARGED_CASES)[CHARGED_CASES[0]]
    problems = []

    def layout(where):
        if view.phone:
            check(page, where, problems)
        else:
            problems.extend(f"{where}: {issue}" for issue in page.evaluate(CHECK)["problems"])
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not contrast_failures(theme_samples(page))

    def only(record_type):
        if view.phone:
            page.get_by_role("button", name=re.compile("^Filter and sort")).click()
        more = page.get_by_role("button", name=re.compile("^More filters"))
        if more.get_attribute("aria-expanded") != "true":
            more.click()
        pick(field(page, "Record type"), label=record_type)
        page.get_by_role("button", name="Apply", exact=True).click()

    sign_in(page, "demo_billing", demo.password)
    page.goto(reverse("billing:case-lines", args=[case.pk]))
    page.get_by_role("link", name="Add line").click()
    field(page, "Code").fill(CODE)
    field(page, "Description").fill("Extra handling (demonstration)")
    field(page, "Service date").fill(timezone.localdate().isoformat())
    field(page, "Reason for adding").fill(LINE_REASON)
    page.get_by_role("button", name="Add line").click()
    expect(page.get_by_text(CODE, exact=True).first).to_be_visible()
    line = ChargeLine.objects.get(case=case, code=CODE)

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    retention = page.get_by_role("region", name="Retention")
    retention.get_by_role("link", name="Place retention hold").click()
    field(page, "Reason").fill(HOLD_REASON)
    page.get_by_role("button", name="Place retention hold").click()
    expect(page.get_by_role("region", name="Retention")).to_contain_text("On retention hold")
    [hold] = case.retention_holds.filter(released_at__isnull=True)

    page.goto(reverse("access_review:patient", args=[case.patient_id]))
    main = page.get_by_role("main")
    rows = main.locator("tbody tr")
    for record, action, key in (
        ("Charge line", "Charge line added", line.pk),
        ("Retention hold", "Retention hold placed", hold.pk),
    ):
        only(record)
        row = rows.filter(has_text=re.compile(rf"Key\s{key}\b")).filter(has_text=action)
        expect(row).to_contain_text(case.number)
        expect(row).to_contain_text(case.patient.number)
        layout(record)
    for private in (CODE, LINE_REASON, HOLD_REASON, case.patient.family_name):
        expect(main).not_to_contain_text(private)

    # An export can cover the cases of several patients. The list for the whole laboratory counts
    # them, and the patient's report names only the patient's own.
    page.context.clear_cookies()
    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("billing:export-create"))
    dates = ChargeLine.objects.filter(voided_at__isnull=True).values_list("service_date", flat=True)
    field(page, "From").fill(min(dates).isoformat())
    field(page, "To").fill(max(dates).isoformat())
    page.get_by_role("button", name="Export lines").click()
    expect(page.get_by_text(re.compile(r"^Export \d+ recorded"))).to_be_visible()
    export = ChargeExport.objects.get()
    covered = set(export.lines.values_list("case__number", flat=True))
    assert case.number in covered

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("access_review:workspace"))
    only("Charge export")
    count = f"{len(covered)} case" + ("" if len(covered) == 1 else "s")
    expect(rows.first.locator("td").nth(2)).to_contain_text(count)
    expect(rows.first.locator("td").nth(3)).to_have_text(count)
    layout("export in the whole list")
    open_help(page)
    assert help_id(page) == "access-review-activity"
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    page.goto(reverse("access_review:patient", args=[case.patient_id]))
    only("Charge export")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text(case.number)
    layout("export in the patient's report")
    assert not problems, "\n".join(problems)
