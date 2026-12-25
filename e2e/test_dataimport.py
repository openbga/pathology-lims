"""Import and export in the browser: a supervisor corrects a refused file, imports organizations
and a clinician, and downloads a file that changes nothing when it is chosen again. On a phone
(dark) and a desktop (light). Synthetic data only."""

import os

import pytest
from conftest import View
from django.urls import reverse
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_amendment_categories import read_help
from test_panel_spacing import CHECK
from test_phone_layout import check

from clients.models import Client, Clinician
from core.models import AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)


def fits(page: Page, view: View, name: str):
    problems = []
    if folder := os.environ.get("DATAIMPORT_SHOTS"):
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


def choose(page: Page, text: str | bytes):
    body = text if isinstance(text, bytes) else text.encode()
    file = {"name": "list.csv", "mimeType": "text/csv", "buffer": body}
    field(page, "CSV file").set_input_files(file)
    page.get_by_role("button", name="Review file").click()


def test_organizations_and_a_clinician_come_from_files(page: Page, view: View, demo):
    seeded = Client.objects.get(account_number="EXDERM")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("dataimport:index"))
    expect(page.get_by_role("heading", level=1, name="Import and export")).to_be_visible()
    fits(page, view, "index")
    read_help(page, page, "Import and export", "Import records")
    page.get_by_role("link", name="Import client organizations").click()
    fits(page, view, "choose a file")
    read_help(page, page, "Import records from a file", "Import a file")

    # Nothing chosen, then one row that cannot be saved.
    page.get_by_role("button", name="Review file").click()
    expect(field(page, "CSV file")).to_have_attribute("aria-invalid", "true")
    header = "account_code,name,parent_account_code,city\n"
    choose(page, f"{header}IMP-1,Imported Group,,Sampletown\nIMP-2,Imported Unit,NONE,\n")
    expect(page.get_by_text("1 of 2 rows cannot be imported")).to_be_visible()
    row = page.get_by_role("row").filter(has_text="IMP-2")
    expect(row).to_contain_text("No client organization has the account code NONE.")
    expect(page.get_by_role("button", name="Import file")).to_have_count(0)
    fits(page, view, "errors")

    page.get_by_role("link", name="Choose another file").click()
    rows = "IMP-1,Imported Group,,Sampletown\nIMP-2,Imported Unit,IMP-1,\n"
    choose(page, f"{header}{rows}exderm,{seeded.name},,Newtown\n")
    expect(page.get_by_text("The file adds 2, changes 1 and leaves 0")).to_be_visible()
    changed = page.get_by_role("row").filter(has_text="exderm")
    expect(changed.locator("del").first).to_be_visible()
    assert Client.objects.filter(account_number__startswith="IMP").count() == 0
    fits(page, view, "review")
    page.get_by_role("button", name="Import file").click()
    reason = field(page, "Reason for change")
    expect(reason).to_have_attribute("aria-invalid", "true")
    reason.fill("New list from the group")
    page.get_by_role("button", name="Import file").click()
    expect(page.get_by_text("2 added, 1 changed and 0 already the same")).to_be_visible()
    assert Client.objects.get(account_number="IMP-2").parent.name == "Imported Group"
    seeded.refresh_from_db()
    assert seeded.city == "Newtown"
    event = AuditEvent.objects.filter(action="client.updated").latest("occurred_at")
    assert event.reason.startswith("New list from the group\nImported from a CSV file")

    page.goto(reverse("dataimport:upload", args=["clinicians"]))
    choose(
        page,
        "identifiers;family_name;account_codes\nCLIENT:IMP-77;Sample-Import;IMP-1\n",
    )
    expect(page.get_by_text("No existing record changes")).to_be_visible()
    page.get_by_role("button", name="Import file").click()
    expect(page.get_by_text("1 added, 0 changed")).to_be_visible()
    assert Clinician.objects.get(family_name="Sample-Import").identifiers.count() == 1

    # What was imported is in the download, and the download changes nothing.
    for kind in ("client organizations", "clinicians"):
        page.goto(reverse("dataimport:index"))
        with page.expect_download() as download:
            page.get_by_role("link", name=f"Download {kind}").click()
        body = download.value.path().read_bytes()
        assert b"IMP-" in body
        page.get_by_role("link", name=f"Import {kind}").click()
        choose(page, body)
        expect(page.get_by_text("Nothing to import")).to_be_visible()
    fits(page, view, "nothing to import")


def test_client_services_see_their_own_kinds_only(page: Page, demo):
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("dataimport:index"))
    expect(page.get_by_role("link", name="Import clinicians")).to_be_visible()
    expect(page.get_by_role("link", name="Import stains")).to_have_count(0)
