"""A laboratory supervisor downloads the demonstration's paper shapes template, has a faulty copy
refused, reviews the corrected copy and imports it as a new template. Plus the phone sweep of the
import page in both themes."""

import json

import pytest
from conftest import View
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


def choose(page: Page, path):
    page.locator('input[type="file"][name="file"]').set_input_files(path)
    page.get_by_role("button", name="Preview import").click()


def test_supervisor_downloads_and_imports_a_template_file(page: Page, demo, view: View, tmp_path):
    from catalog.models import ReportTemplate

    paper = ReportTemplate.objects.get(code="DEMO-PAPER")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("catalog:report-template-detail", args=(paper.pk,)))
    with page.expect_download() as download:
        page.get_by_role("link", name="Download template file").click()
    assert download.value.suggested_filename == "report-template-DEMO-PAPER-version-1.json"
    saved = tmp_path / "paper.json"
    download.value.save_as(saved)
    document = json.loads(saved.read_text(encoding="utf-8"))
    assert document["template"]["code"] == "DEMO-PAPER"

    page.goto(reverse("catalog:report-template-list"))
    page.get_by_role("link", name="Import report template").click()
    expect(page.get_by_role("heading", level=1, name="Import report template")).to_be_visible()
    choose(page, saved)
    expect(
        page.get_by_text("A report template here already has the code DEMO-PAPER.")
    ).to_be_visible()

    document["template"]["code"] = "DEMO-PAPER-COPY"
    document["template"]["name"] = "Demonstration copy — Paper shapes"
    copy = tmp_path / "copy.json"
    copy.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    choose(page, copy)
    expect(page.get_by_text("Review before importing")).to_be_visible()
    expect(page.get_by_role("heading", name="Definition preview")).to_be_visible()
    assert ReportTemplate.objects.filter(code="DEMO-PAPER-COPY").count() == 0
    page.get_by_label("Note").fill("Copied to try the import")
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    page.get_by_role("button", name="Import report template").click()

    expect(page.get_by_text("Report template imported as version 1.")).to_be_visible()
    expect(
        page.get_by_role("heading", level=1, name="Demonstration copy — Paper shapes")
    ).to_be_visible()
    expect(page.get_by_text("Copied to try the import")).to_be_visible()
    imported = ReportTemplate.objects.get(code="DEMO-PAPER-COPY")
    assert imported.revision == 1 and imported.is_active


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_import_page_fits_a_phone(page: Page, demo, phone, scheme, tmp_path):
    from catalog import report_template_files as files
    from catalog import report_templates as templates
    from catalog.models import ReportTemplate

    paper = ReportTemplate.objects.get(code="DEMO-PAPER")
    document = json.loads(files.export_file(templates.current_template(paper)))
    document["template"]["code"] = "DEMO-PAPER-PHONE"
    document["template"]["name"] = "Demonstration phone copy"
    path = tmp_path / "phone.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("catalog:report-template-import"))
    check(page, "import", problems)
    choose(page, path)
    expect(page.get_by_text("Review before importing")).to_be_visible()
    check(page, "import review", problems)
    assert not problems, "\n".join(problems)
