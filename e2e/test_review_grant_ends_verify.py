"""Save the days drawn on the portal access form through an error and another submission."""

from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_review_grant_ends import fits_page
from test_review_grant_ends import operator as operator
from test_review_grant_ends import portal_grants as portal_grants

from clients.models import PortalAccess

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def initial_lab_zone(settings):
    settings.TIME_ZONE = "Etc/UTC"


def hidden_day(visible_day, name):
    return visible_day.locator("xpath=ancestor::form").locator(f'input[type=hidden][name="{name}"]')


def open_portal(page, operator, organization, username):
    operator("client_services")
    page.goto(reverse("clients:client-detail", args=[organization.pk]))
    page.get_by_role("link", name=f"Set access for {username}", exact=True).click()
    if username == "ended":
        expect(page.get_by_text("Access ended", exact=True)).to_be_visible()
    return field(page, "Last day of this access (optional)")


def choose_intake_site(page):
    page.get_by_role("radio", name="Listed sites only").check()
    page.get_by_text("Receiving dock (INTAKE)", exact=True).click()


def test_portal_keeps_drawn_end_after_date_error_zone_change_and_scope_edit(
    page, view, operator, portal_grants, settings
):
    organization, past, _ = portal_grants
    access = PortalAccess.objects.get(user__username="ended")
    original = access.ends_at
    last_day = open_portal(page, operator, organization, "ended")
    shown = hidden_day(last_day, "shown_last_day")
    expect(last_day).to_have_value(past.isoformat())
    expect(shown).to_have_value(past.isoformat())
    settings.TIME_ZONE = "Asia/Tokyo"
    choose_intake_site(page)
    reason = field(page, "Reason for change")
    reason.fill("Keep the scheduled end while changing the saved site.")
    wrong = (past - timedelta(days=2)).isoformat()
    last_day.fill(wrong)
    save = page.get_by_role("button", name="Save access")
    save.click()
    form = last_day.locator("xpath=ancestor::form")
    expect(form.get_by_text("Choose today or a later day.", exact=True)).to_be_visible()
    expect(last_day).to_be_focused()
    expect(last_day).to_have_value(wrong)
    expect(shown).to_have_value(past.isoformat())
    expect(reason).to_have_value("Keep the scheduled end while changing the saved site.")
    access.refresh_from_db()
    assert access.whole_organization and access.ends_at == original

    last_day.fill(past.isoformat())
    save.click()
    expect(page.get_by_text("Portal access saved.")).to_be_visible()
    access.refresh_from_db()
    assert not access.whole_organization
    assert list(access.sites.values_list("code", flat=True)) == ["INTAKE"]
    assert access.ends_at == original
    displayed = past + timedelta(days=1)
    row = page.get_by_role("row").filter(has_text="ended@example.invalid")
    expect(row).to_contain_text(f"Only what it sent itself (access ended after {displayed})")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    fits_page(page)


@pytest.mark.parametrize("username", ["ended", "ending"])
def test_pre_upgrade_portal_form_can_correct_a_reason_and_keep_an_untouched_end(
    page, operator, portal_grants, settings, username
):
    organization, past, future = portal_grants
    original = PortalAccess.objects.get(user__username=username).ends_at
    settings.TIME_ZONE = "Asia/Tokyo"
    last_day = open_portal(page, operator, organization, username)
    shown = ((past if username == "ended" else future) + timedelta(days=1)).isoformat()
    expect(last_day).to_have_value(shown)
    # Only the first, pre-upgrade page has the old markup. Submit the redrawn form untouched.
    hidden_day(last_day, "shown_last_day").evaluate("el => el.remove()")
    if username == "ended":
        choose_intake_site(page)
    else:
        page.get_by_role("radio", name="The whole organization").check()
    reason = field(page, "Reason for change")
    save = page.get_by_role("button", name="Save access")
    save.click()
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(last_day).to_have_value(shown)
    reason.fill("Change the scope and keep the existing last day.")
    save.click()
    expect(page.get_by_text("Portal access saved.")).to_be_visible()
    access = PortalAccess.objects.get(user__username=username)
    assert access.whole_organization == (username == "ending")
    assert access.ends_at == original
