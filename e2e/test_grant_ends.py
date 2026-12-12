"""Last days of access grants, in the browser: client services sets a last day on a client portal
account's access (a past day refused on the field with what was typed kept; a later day saved and
shown on the organization's page, at every width and theme) and reads the page of access whose end
has passed. The frame defines no capability (accounts.roles.CAPABILITIES), so there is no capability
end to set. Synthetic demonstration data only."""

import re
from datetime import timedelta

import pytest
from conftest import View
from django.contrib.auth import get_user_model
from django.db import transaction
from helpers import field, sign_in
from playwright.sync_api import Page, expect

from accounts.grant_ends import end_of, today

pytestmark = pytest.mark.django_db(transaction=True)

User = get_user_model()
PORTAL_ACCOUNT = "demo_client_site"
# Set access's own wording (accounts.grant_ends.PORTAL_PAST_DAY), as the whole text of an element:
# the page help quotes it too.
PAST_DAY = re.compile(r"^Choose today or a later day\.$")


def day_text(day) -> str:
    return day.strftime("%Y-%m-%d")


def no_sideways_scroll(page: Page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), (
        "the page scrolls sideways"
    )


def hospital():
    from clients.models import Client

    return Client.objects.get(account_number="EXCH")


def portal_row(page: Page):
    person = User.objects.get(username=PORTAL_ACCOUNT)
    return page.get_by_role("row").filter(has_text=person.get_full_name() or PORTAL_ACCOUNT)


def open_set_access(page: Page):
    page.goto(f"/clients/{hospital().pk}/")
    portal_row(page).get_by_role("link", name=re.compile("^Set access")).click()
    expect(page.get_by_role("button", name="Save access")).to_be_visible()


def test_set_a_last_day_on_portal_access(page: Page, demo, view: View):
    from clients.models import PortalAccess

    sign_in(page, "demo_client_services", demo.password)
    open_set_access(page)
    form = page.get_by_role("dialog")
    expect(form).to_contain_text("patient names and signed reports")
    expect(form).to_contain_text("Cases without a site require whole-organization access.")
    expect(form).to_contain_text("active contacts who serve the whole organization stay visible")
    last_day = field(page, "Last day of this access (optional)")
    # controls.js turns the date input into a text field with a picker (YYYY-MM-DD).
    expect(last_day).to_have_attribute("data-vr-date", "date")
    seeded = PortalAccess.objects.get(user__username=PORTAL_ACCOUNT).ends_at  # the demo's own

    yesterday = today() - timedelta(days=1)
    last_day.fill(day_text(yesterday))
    field(page, "Reason for change").fill("Synthetic: contract ends")
    page.get_by_role("button", name="Save access").click()
    expect(page.get_by_text(PAST_DAY)).to_be_visible()
    expect(last_day).to_have_value(day_text(yesterday))
    expect(field(page, "Reason for change")).to_have_value("Synthetic: contract ends")
    expect(last_day).to_have_attribute("aria-invalid", "true")
    if view.phone:
        for target in (last_day, page.get_by_text(PAST_DAY)):
            target.scroll_into_view_if_needed()
            box = target.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= view.viewport["width"] + 1
        no_sideways_scroll(page)
    assert PortalAccess.objects.get(user__username=PORTAL_ACCOUNT).ends_at == seeded

    later = today() + timedelta(days=30)
    last_day.fill(day_text(later))
    page.get_by_role("button", name="Save access").click()
    expect(page.get_by_text("Portal access saved.")).to_be_visible()
    expect(portal_row(page)).to_contain_text(f"Last day {day_text(later)}")
    access = PortalAccess.objects.get(user__username=PORTAL_ACCOUNT)
    assert access.ends_at == end_of(later)
    if view.phone:
        no_sideways_scroll(page)
    assert page.console_errors == []


def test_ended_portal_access_is_shown_as_ended(page: Page, demo):
    from clients.models import PortalAccess

    access = PortalAccess.objects.get(user__username=PORTAL_ACCOUNT)
    ended_day = today() - timedelta(days=3)
    access.ends_at = end_of(ended_day)
    with transaction.atomic():  # setting an end takes the account's access gate
        access.save(update_fields=["ends_at"])

    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/clients/{hospital().pk}/")
    expect(portal_row(page)).to_contain_text(
        f"No cases or reports (access ended after {day_text(ended_day)})"
    )
    portal_row(page).get_by_role("link", name=re.compile("^Set access")).click()
    expect(page.get_by_text("Access ended", exact=True)).to_be_visible()
    expect(page.get_by_role("dialog")).to_contain_text(
        "This account sees no sites, cases or reports."
    )
    expect(field(page, "Last day of this access (optional)")).to_have_value(day_text(ended_day))
    assert page.console_errors == []
