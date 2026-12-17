"""First-run setup of a self-hosted laboratory, from an empty database: `setup_lab` creates the
laboratory, the six role groups and the first administrator; that administrator signs in, finds the
empty workspace, reads the laboratory profile and security settings, and adds the first client
organization. Run at desktop and phone widths in both themes. A phone sweep checks the pages of an
empty laboratory for sideways scrolling and 44 px targets."""

import io
import re

import pytest
from conftest import View
from django.core.management import call_command
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import PHONES, check

pytestmark = pytest.mark.django_db(transaction=True)

LAB_NAME = "Example Setup Pathology Laboratory"
ADMIN = "setup_admin"
PASSWORD = "e2e-setup-harbor-lantern-5927"


@pytest.fixture
def fresh_lab(transactional_db, monkeypatch):
    """What an operator does on a new deployment: `manage.py setup_lab`, once, on an empty
    database (no demonstration seed)."""
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", PASSWORD)
    out = io.StringIO()
    call_command(
        "setup_lab",
        lab_name=LAB_NAME,
        admin_username=ADMIN,
        admin_email="setup-admin@example.invalid",
        admin_first_name="Setup",
        admin_last_name="Administrator",
        stdout=out,
    )
    return out.getvalue()


def test_setup_lab_creates_the_laboratory_the_roles_and_the_first_administrator(fresh_lab):
    from django.contrib.auth.models import Group

    from accounts.models import User
    from accounts.roles import ROLES
    from clients.models import Client
    from core.models import Lab

    assert "Setup complete." in fresh_lab
    assert Lab.objects.get().name == LAB_NAME
    assert set(Group.objects.values_list("name", flat=True)) == set(ROLES)
    admin = User.objects.get(username=ADMIN)
    assert admin.is_staff and admin.is_superuser
    assert set(admin.groups.values_list("name", flat=True)) == {"admin"}
    assert not Client.objects.exists()

    # Run again: nothing is created, changed or reset.
    out = io.StringIO()
    call_command("setup_lab", lab_name=LAB_NAME, admin_username=ADMIN, stdout=out)
    assert "Nothing to change; the lab is already set up." in out.getvalue()
    assert User.objects.count() == 1


def test_the_first_administrator_finds_an_empty_workspace_and_adds_the_first_client(
    page: Page, fresh_lab, view: View
):
    from clients.models import Client

    sign_in(page, ADMIN, PASSWORD)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    # The laboratory's name is the one setup was given.
    expect(page.locator(".vr-topbar")).to_contain_text(LAB_NAME)
    # The Administrator's page opens first; the new laboratory's organizations are on the
    # Accessioning and client services page, which an administrator may open too.
    expect(page.get_by_role("region", name="At risk")).to_be_visible()
    page.goto("/?role=client_services")
    recent = page.get_by_role("region", name="Recently added organizations")
    expect(recent).to_contain_text("No client organizations yet")

    page.goto("/lab/profile/")
    expect(page.get_by_role("main")).to_contain_text(LAB_NAME)
    page.goto("/lab/security/")
    expect(page.get_by_role("heading", level=1, name="Security settings")).to_be_visible()
    # The administrator also does the operational roles' work and so manages client organizations.
    page.goto("/clients/")
    expect(page.get_by_role("heading", level=1, name="Client organizations")).to_be_visible()
    page.get_by_role("link", name="New organization").first.click()
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    field(form, "Organization name").fill("Example First Client")
    form.get_by_role("button", name="Create organization", exact=True).click()
    expect(page.get_by_text("Example First Client added.")).to_be_visible()
    assert Client.objects.get().name == "Example First Client"
    page.goto("/?role=client_services")
    expect(page.get_by_role("region", name="Recently added organizations")).to_contain_text(
        "Example First Client"
    )
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
    assert not page.console_errors, page.console_errors


SETUP_PAGES = [
    "/",
    "/clients/",
    "/clients/new/",
    "/lab/profile/",
    "/lab/profile/edit/",
    "/lab/profile/logo/",
    "/lab/profile/certificates/new/",
    "/lab/contacts/security/",
    "/lab/contacts/privacy/",
    "/lab/security/",
    "/lab/security/second-factor/",
    "/lab/security/sessions/staff/",
    "/lab/security/sessions/portal/",
    "/lab/record-retention/",
    "/lab/scheduled-jobs/",
    "/lab/announcements/",
    "/lab/announcements/new/",
    "/whats-new/",
]


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_setup_pages_of_an_empty_laboratory_fit_a_phone(page: Page, fresh_lab, phone, theme):
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=theme)
    sign_in(page, ADMIN, PASSWORD)
    expect(page.get_by_role("heading", level=1, name=re.compile("Dashboard"))).to_be_visible()
    problems = []
    for url in SETUP_PAGES:
        response = page.goto(url)
        assert response.status == 200, url
        check(page, url, problems)
    assert not problems, "\n".join(problems)
