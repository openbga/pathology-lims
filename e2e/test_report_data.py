"""Report data files in the browser: a Laboratory supervisor sets the section codes, a report is
signed, and staff and the ordering client download its JSON copy. On a phone (dark) and a desktop
(light). Synthetic data only."""

import json
import os

import pytest
from conftest import View
from django.urls import reverse
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_amendment_categories import read_help
from test_panel_spacing import CHECK
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_codes_are_set_and_the_signed_report_is_downloaded_as_data(page: Page, view: View, demo):
    from accounts.models import User
    from cases.seed import demo_cases
    from core.models import AccessRecord
    from reports.models import ReportVersion
    from reports.tests.conftest import sign

    def fits(name):
        problems = []
        if folder := os.environ.get("REPORT_DATA_SHOTS"):
            shot = f"{folder}/{name.replace(' ', '-')}-{'phone' if view.phone else 'desktop'}.png"
            page.screenshot(path=shot, full_page=True, animations="disabled")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if view.phone:
            check(page, name, problems)
        samples = theme_samples(page)
        assert samples["scheme"] == view.theme
        problems.extend(contrast_failures(samples))
        problems.extend(page.evaluate(CHECK)["problems"])
        assert not problems, problems

    def download(link, name):
        with page.expect_download() as event:
            link.click()
        assert event.value.suggested_filename == name
        return json.loads(event.value.path().read_text())

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("reports:section_codes"))
    expect(page.get_by_role("heading", level=1, name="Report section codes")).to_be_visible()
    codes = page.get_by_role("table", name="Current codes")
    diagnosis = codes.get_by_role("row").filter(
        has=page.get_by_role("rowheader", name="Diagnosis", exact=True)
    )
    expect(diagnosis).to_contain_text("DEMO-DIAGNOSIS")
    fits("section codes")
    read_help(page, page, "Report section codes", "Set the codes")
    page.get_by_role("link", name="Edit section codes", exact=True).click()
    form = page.get_by_role("dialog", name="Edit section codes")
    expect(field(form, "Diagnosis")).to_have_value("DEMO-DIAGNOSIS")
    fits("edit section codes")
    field(form, "Diagnosis").fill("E2E DX")
    field(form, "Reason for change").fill("Agreed with the synthetic receiver.")
    form.get_by_role("button", name="Save codes", exact=True).click()
    expect(form.get_by_text("Write the code without spaces.")).to_be_visible()
    expect(field(form, "Reason for change")).to_have_value("Agreed with the synthetic receiver.")
    field(form, "Diagnosis").fill("E2E-DX")
    form.get_by_role("button", name="Save codes", exact=True).click()
    expect(diagnosis).to_contain_text("E2E-DX")
    expect(page.get_by_text("Revision 2 saved")).to_be_visible()
    fits("section codes changed")

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    sign(User.objects.get(username="demo_pathologist"), case, password=demo.password)
    version = ReportVersion.objects.get(number=f"{case.number}-R1")
    name = f"{version.number}.json"
    opened = AccessRecord.objects.filter(kind="file", object_id=str(version.pk))
    page.goto(reverse("reports:version", args=[version.number]))
    fits("version page")
    copy = download(page.get_by_role("link", name=name, exact=True), name)
    assert copy["format"] == "pl.report-data/1" and copy["section_codes"]["revision"] == 2
    assert {"E2E-DX"} == {
        entry["code"] for entry in copy["sections"] if entry["section"] == "diagnosis"
    }
    assert opened.get().account.username == "demo_supervisor"

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto(reverse("portal:case", args=[case.pk]))
    panel = page.get_by_role("region", name="Report data")
    fits("portal case")
    assert download(panel.get_by_role("link", name=name, exact=True), name) == copy
    assert opened.filter(capacity="client").count() == 1
    assert page.console_errors == []
