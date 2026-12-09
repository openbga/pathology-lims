"""Ordering clinicians: client services records a clinician from the organization's page (an
identifier another clinician already holds asks for confirmation), adds a second organization in
two steps, deactivates an identifier, finds clinicians by an exact identifier and by a name word,
and reads a history that says a name changed without showing it. Billing reads only."""

import re

import pytest
from conftest import View
from helpers import field, grid_search, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check, open_filter_sheet

pytestmark = pytest.mark.django_db(transaction=True)

CLINICIAN = "Example-Varga"
CONFIRM = "This is a different clinician: save anyway"


def no_sideways_scroll(page: Page, view: View):
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]


def tap_target(view: View, locator):
    if view.phone:
        assert locator.bounding_box()["height"] >= 44


def phone_check(page: Page, view: View, where: str, problems: list):
    """The phone sweep (no sideways scroll, no control under 44 px): only on a phone."""
    if view.phone:
        check(page, where, problems)


def search_for(page: Page, view: View, text: str):
    scope = open_filter_sheet(page) if view.phone else page
    box = grid_search(scope, re.compile("^Filter"))
    box.fill(text)
    scope.get_by_role("button", name="Apply").click()
    expect(page).to_have_url(re.compile(r"[?&]q="))


def test_client_services_records_a_clinician_and_finds_them(page: Page, demo, view: View):
    from clients.models import Client, Clinician

    hospital = Client.objects.get(account_number="EXCH")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/clients/{hospital.pk}/")
    problems = []
    panel = page.get_by_role("region", name=re.compile("^Clinicians"))
    expect(panel.get_by_role("link", name=re.compile("Example-Tanaka")).first).to_be_visible()
    phone_check(page, view, "organization page", problems)
    add = panel.get_by_role("link", name="Add clinician")
    tap_target(view, add)
    add.click()

    # The organization is fixed; choose its site and give the details.
    expect(page.get_by_role("heading", level=1, name="New clinician")).to_be_visible()
    field(page, "Family name").fill(CLINICIAN)
    field(page, "Given names").fill("Alex")
    field(page, "Credentials").fill("MD")
    pick(field(page, "Site"), label="Outpatient surgery center (SURG)")
    field(page, "Phone").fill("555-0199")
    pick(field(page, "Urgent findings"), label="Phone")
    pick(field(page, "Identifier scheme"), label="Client's own number")
    field(page, "Identifier").fill("D-07")
    phone_check(page, view, "new clinician form", problems)
    save = page.get_by_role("button", name="Record clinician")
    tap_target(view, save)
    no_sideways_scroll(page, view)
    save.click()

    # Two clinicians hold D-07 already: the notice names them and offers "save anyway".
    notice = page.get_by_role("alert").filter(has_text="Check identifier")
    expect(notice).to_be_visible()
    expect(notice).to_contain_text("Example-Hale")
    expect(notice).to_contain_text("Example-Tanaka")
    assert not Clinician.objects.filter(family_name=CLINICIAN).exists()
    expect(field(page, "Family name")).to_have_value(CLINICIAN)
    phone_check(page, view, "duplicate notice", problems)
    box = field(page, CONFIRM)
    expect(box).not_to_be_checked()
    no_sideways_scroll(page, view)
    box.check()
    page.get_by_role("button", name="Record clinician").click()
    expect(page.get_by_text(f"Alex {CLINICIAN}, MD recorded.")).to_be_visible()
    expect(page.get_by_role("heading", level=1, name=re.compile(CLINICIAN))).to_be_visible()
    clinician = Clinician.objects.get(family_name=CLINICIAN)
    assert clinician.affiliations.get().site.name == "Outpatient surgery center"
    identifiers = page.get_by_role("region", name=re.compile("^Identifiers"))
    expect(identifiers.get_by_role("link", name=re.compile("^D-07"))).to_be_visible()
    phone_check(page, view, "clinician page", problems)

    # Add a second organization in two steps: the organization, then its site or the whole.
    add = page.get_by_role("link", name="Add organization")
    tap_target(view, add)
    add.click()
    pick(field(page, "Client organization"), label="Example Digestive Health Practice")
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_text("Choose another organization")).to_be_visible()
    expect(field(page, "Site")).to_be_visible()
    phone_check(page, view, "add organization, step 2", problems)
    page.get_by_role("button", name="Add organization").click()
    organizations = page.get_by_role("region", name=re.compile("^Organizations"))
    expect(
        organizations.get_by_role("link", name="Example Digestive Health Practice", exact=True)
    ).to_be_visible()
    expect(organizations.get_by_text("The organization as a whole")).to_be_visible()
    assert clinician.affiliations.filter(is_active=True).count() == 2

    # The identifier was written for another clinician's number: deactivate it with a reason.
    identifiers.get_by_role("link", name=re.compile("^D-07")).click()
    expect(page.get_by_text("An identifier's value never changes")).to_be_visible()
    expect(field(page, "Active")).to_be_checked()
    phone_check(page, view, "identifier form", problems)
    field(page, "Active").uncheck()
    field(page, "Reason for change").fill("Written for another clinician's number")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    expect(identifiers.get_by_text("Inactive")).to_be_visible()
    assert not clinician.identifiers.filter(is_active=True).exists()

    # An edit: the history says the family name changed, never what it was or became.
    page.get_by_role("link", name="Edit clinician").click()
    field(page, "Family name").fill("Example-Varga-Ortiz")
    field(page, "Reason for change").fill("Name changed after marriage")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Changes recorded with their reason.")).to_be_visible()
    history = page.get_by_role("region", name=re.compile("^History"))
    expect(history).to_contain_text("Clinician changed")
    expect(history).to_contain_text("Family name")
    expect(history).to_contain_text("Changed")
    expect(history).to_contain_text("Name changed after marriage")
    expect(history).to_contain_text("Identifier deactivated")
    expect(history).to_contain_text("Organization added")
    expect(history).not_to_contain_text("Varga")
    phone_check(page, view, "clinician page with history", problems)

    # The Clinicians list: an identifier is found by its exact value, a name by a word.
    page.get_by_role("link", name="Clinicians", exact=True).first.click()
    expect(page.get_by_role("heading", level=1, name="Clinicians")).to_be_visible()
    search_for(page, view, "0000000104")
    rows = page.locator("table.vr-table tbody tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Example-Tanaka")
    page.goto("/clinicians/")
    search_for(page, view, "000000010")
    expect(page.get_by_text("No clinicians match these filters")).to_be_visible()
    page.goto("/clinicians/")
    search_for(page, view, "okafor")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Example-Okafor")
    phone_check(page, view, "/clinicians/ filtered", problems)
    assert not problems, "\n".join(problems)


def test_billing_reads_clinicians_but_cannot_change_them(page: Page, demo, view: View):
    from clients.models import Clinician

    clinician = Clinician.objects.get(family_name="Example-Tanaka")
    sign_in(page, "demo_billing", demo.password)
    page.goto("/clinicians/")
    expect(page.get_by_role("heading", level=1, name="Clinicians")).to_be_visible()
    expect(page.get_by_role("link", name="Example-Tanaka, Mei")).to_be_visible()
    expect(page.get_by_role("link", name="New clinician")).to_have_count(0)
    problems = []
    phone_check(page, view, "/clinicians/ as billing", problems)
    if view.phone:
        # Each scheme and its number share the width beside the Identifiers label.
        row = page.get_by_role("row").filter(has_text="Example-Hale, Avery")
        first_value = row.get_by_text("0000000101", exact=True).bounding_box()
        next_scheme = row.get_by_text("Client's own number", exact=True).bounding_box()
        assert next_scheme["y"] >= first_value["y"] + first_value["height"]

    page.get_by_role("link", name="Example-Tanaka, Mei").click()
    expect(page.get_by_role("heading", level=1, name=re.compile("Example-Tanaka"))).to_be_visible()
    expect(page.get_by_text("0000000104").first).to_be_visible()
    for name in ("Edit clinician", "Add organization", "Add identifier"):
        expect(page.get_by_role("link", name=name)).to_have_count(0)
    expect(page.locator("a[href*='/identifiers/']")).to_have_count(0)
    phone_check(page, view, "clinician page as billing", problems)
    assert not problems, "\n".join(problems)

    # The server refuses what the page does not offer.
    for path in ("new/", f"{clinician.pk}/edit/", f"{clinician.pk}/identifiers/new/"):
        response = page.goto(f"/clinicians/{path}")
        assert response.status == 403, path
