"""Client services adds a site, sets a contact's responsibilities and sites, narrows a portal
account to sites, and reads the organization's timeline; tap-to-call links on a phone. Plus the
phone sweep of the client pages (staff and portal, both themes): no sideways scroll, no control
under 44 px outside running text."""

import re

import pytest
from conftest import View
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check, open_filter_sheet

pytestmark = pytest.mark.django_db(transaction=True)


def test_client_services_keeps_sites_contacts_and_portal_access(page: Page, demo, view: View):
    from clients.models import Client, PortalAccess

    viewport = view.viewport
    hospital = Client.objects.get(account_number="EXCH")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/clients/{hospital.pk}/")
    expect(page.get_by_role("heading", level=1, name=hospital.name)).to_be_visible()

    # Tap-to-call and tap-to-email on contacts.
    contacts = page.get_by_role("region", name=re.compile("^Contacts"))
    call = contacts.locator("a[href^='tel:']").first
    expect(call).to_be_visible()
    expect(contacts.locator("a[href^='mailto:']").first).to_be_visible()
    if view.phone:
        assert call.bounding_box()["height"] >= 44

    # A new site.
    page.get_by_role("link", name="Add site").click()
    field(page, "Site name").fill("Day surgery annex")
    field(page, "Site code").fill("ANNEX")
    page.get_by_role("button", name="Add site").click()
    expect(page.get_by_text("Site saved.")).to_be_visible()
    expect(page.get_by_role("link", name="Day surgery annex")).to_be_visible()

    # The surgical services coordinator now also serves the new site.
    page.get_by_role("link", name="Synthetic Surgical Services Coordinator").click()
    page.get_by_text("Day surgery annex (ANNEX)", exact=True).click()
    field(page, "Reason for change").fill("Covers the day surgery annex too")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Contact saved.")).to_be_visible()

    # Widen the narrowed portal account to a second site.
    page.get_by_role("link", name=re.compile("^Set access")).click()
    page.get_by_text("Main campus (MAIN)", exact=True).click()
    field(page, "Reason for change").fill("Now also sends from the main campus")
    page.get_by_role("button", name="Save access").click()
    expect(page.get_by_text("Portal access saved.")).to_be_visible()
    access = PortalAccess.objects.get(user__username="demo_client_site")
    assert sorted(access.sites.values_list("code", flat=True)) == ["MAIN", "SURG"]

    # The timeline shows the changes; filtered to the site changes, through the sheet on a
    # phone.
    page.get_by_role("link", name="Timeline").first.click()
    expect(page.get_by_role("heading", level=1, name=re.compile("^Timeline"))).to_be_visible()
    expect(page.get_by_text("Portal access set").first).to_be_visible()
    scope = open_filter_sheet(page) if view.phone else page
    pick(field(scope, "Kind"), label="Sites")
    scope.get_by_role("button", name="Apply").click()
    expect(page).to_have_url(re.compile(r"kind=sites"))
    expect(page.get_by_text("Site created").first).to_be_visible()
    expect(page.get_by_text("Portal access set")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth") <= viewport["width"]


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_client_pages_fit_a_phone(page: Page, demo, phone, scheme):
    from accounts.models import User
    from clients.models import Client

    practice = Client.objects.get(account_number="EXDERM")
    contact = practice.contacts.first()
    portal_user = User.objects.get(username="demo_client")
    site = practice.sites.first()
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_client_services", demo.password)
    for url in (
        f"/clients/{practice.pk}/",
        f"/clients/{practice.pk}/timeline/",
        f"/clients/{practice.pk}/sites/new/",
        f"/clients/{practice.pk}/sites/{site.pk}/",
        f"/clients/{practice.pk}/contacts/new/",
        f"/clients/{practice.pk}/contacts/{contact.pk}/",
        f"/clients/{practice.pk}/portal-accounts/{portal_user.pk}/access/",
        "/clients/?organization_type=physician_practice",
        "/clients/new/",
    ):
        page.goto(url)
        check(page, url, problems)
    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto("/portal/")
    check(page, "/portal/", problems)
    page.context.clear_cookies()
    sign_in(page, "demo_client_site", demo.password)
    page.goto("/portal/")
    check(page, "/portal/ (narrowed to one site)", problems)
    assert not problems, "\n".join(problems)
