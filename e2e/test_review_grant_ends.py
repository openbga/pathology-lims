"""Last-day fields and validation feedback of client portal access, at both reference widths and
themes. The frame defines no capability, so there is no capability end to set or report."""

import re
import secrets
from datetime import timedelta

import pytest
from django.db import transaction
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import expect

from accounts.grant_ends import end_of, today
from accounts.models import User
from clients.models import Client, ClientSite, PortalAccess

pytestmark = pytest.mark.django_db(transaction=True)

PAST_DAY_ERROR = re.compile(r"^Choose today or a later day\.")


@pytest.fixture
def operator(page):
    def enter(role, *, owner=False):
        password = secrets.token_urlsafe(24)
        person = make_user("review-operator", password, role)
        if owner:
            person.is_staff = person.is_superuser = True
            person.save(update_fields=["is_staff", "is_superuser"])
        sign_in(page, person.username, password)

    return enter


@pytest.fixture
def portal_grants():
    organization = Client.objects.create(
        name="Example Synthetic Cooperative", account_number="RVIEW"
    )
    site = ClientSite.objects.create(client=organization, name="Receiving dock", code="INTAKE")
    yesterday = today() - timedelta(days=2)
    later = today() + timedelta(days=7)
    with transaction.atomic():
        for name in ("ended", "ending", "undated", "unset"):
            person = User.objects.create_user(
                username=name, email=f"{name}@example.invalid", client=organization
            )
            if name == "unset":
                continue
            last_day = {"ended": yesterday, "ending": later, "undated": None}[name]
            access = PortalAccess.objects.create(
                user=person,
                client=organization,
                whole_organization=name != "ending",
                ends_at=end_of(last_day),
            )
            if name == "ending":
                access.sites.add(site)
    return organization, yesterday, later


def horizontally_visible(element, width):
    expect(element).to_be_visible()
    box = element.bounding_box()
    assert box["x"] >= -1 and box["x"] + box["width"] <= width + 1, box


def fits_page(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.console_errors == []


def test_portal_rows_and_validation_then_clear_ended_access(page, view, portal_grants, operator):
    organization, yesterday, later = portal_grants
    operator("client_services")
    page.goto(reverse("clients:client-detail", args=[organization.pk]))
    root = page.locator("html")
    expect(root).to_have_attribute("data-bs-theme", view.theme)

    panel = page.get_by_role("region", name=re.compile("^Portal accounts"))

    def scope_cell(username):
        row = panel.get_by_role("row").filter(has_text=f"{username}@example.invalid")
        return row.get_by_role("cell").first

    ended_scope = f"Only what it sent itself (access ended after {yesterday})"
    # A dated, undated, ended and never-saved grant coexist in the same Sees column.
    for name, expected in (
        ("ended", ended_scope),
        ("ending", f"Receiving dock Last day {later}"),
        ("undated", "The whole organization"),
        ("unset", "Only what it sent itself (access not set)"),
    ):
        cell = scope_cell(name)
        # Adjacent HTML elements separate the site and its date visually.
        expect(cell).to_have_text(expected, use_inner_text=True)
        horizontally_visible(cell, view.viewport["width"])
    fits_page(page)

    panel.get_by_role("link", name="Set access for ended", exact=True).click()
    expect(page.get_by_text("Access ended", exact=True)).to_be_visible()
    last_day = field(page, "Last day of this access (optional)")
    reason = field(page, "Reason for change")
    expect(last_day).to_have_value(yesterday.isoformat())
    horizontally_visible(last_day, view.viewport["width"])
    new_past = (yesterday - timedelta(days=1)).isoformat()
    last_day.fill(new_past)
    reason.fill("Resume organization access after renewal.")
    page.get_by_role("button", name="Save access").click()
    error = page.get_by_text(PAST_DAY_ERROR)
    expect(error).to_be_visible()
    expect(last_day).to_have_value(new_past)
    expect(last_day).to_be_focused()
    expect(last_day).to_have_accessible_description(re.compile(r"Choose today or a later day\."))
    expect(reason).to_have_value("Resume organization access after renewal.")
    horizontally_visible(error, view.viewport["width"])
    fits_page(page)

    last_day.fill("")
    page.get_by_role("button", name="Save access").click()
    expect(page.get_by_text("Portal access saved.")).to_be_visible()
    expect(scope_cell("ended")).to_have_text("The whole organization")
    assert PortalAccess.objects.get(user__username="ended").ends_at is None
    fits_page(page)
