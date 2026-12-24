"""A remote site in the browser: a Laboratory supervisor adds it, the case's pathologist chooses it
when they sign, the report shows its code, and the list names who used it. On a phone (dark) and a
desktop (light). Rendering the PDF needs WeasyPrint's libraries. Synthetic data only."""

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_amendment_categories import read_help
from test_diagnosis import PASSWORD
from test_phone_layout import check
from test_sign_out import drafted_case, sign_button, signer

pytestmark = pytest.mark.django_db(transaction=True)

LOCATION = "9 Invented Mews, Exampleton"


def test_a_remote_site_goes_from_setup_to_the_report_and_back(page: Page, view: View, demo):
    from core.signoffs import name_of
    from reports.models import RemoteSite

    problems = []

    def fits(name):
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if view.phone:
            check(page, name, problems)

    person = signer("e2e_remote_signer")
    case = drafted_case("E2E-REMOTE", person)

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("catalog:remote-site-list"))
    expect(page.get_by_role("heading", level=1, name="Remote sites")).to_be_visible()
    expect(page.get_by_text("Nobody yet").first).to_be_visible()
    fits("remote site list")
    read_help(page, page, "Remote sites", "Add a remote site")
    page.get_by_role("link", name="New remote site", exact=True).first.click()
    form = page.get_by_role("dialog", name="New remote site")
    expect(field(form, "Location")).to_be_visible()
    fits("new remote site dialog")
    field(form, "Code").fill("e2e-rs-9")
    field(form, "Name").fill("Reading room nine")
    form.get_by_role("button", name="Create remote site", exact=True).click()
    expect(field(form, "Location")).to_be_focused()
    expect(field(form, "Code")).to_have_value("e2e-rs-9")
    field(form, "Location").fill(LOCATION)
    form.get_by_role("button", name="Create remote site", exact=True).click()
    expect(page.get_by_text("Nobody has used this site")).to_be_visible()
    expect(page.get_by_text(LOCATION, exact=True).first).to_be_visible()
    fits("remote site record")
    site = RemoteSite.objects.get(code="E2E-RS-9")

    page.context.clear_cookies()
    sign_in(page, person.username, PASSWORD)
    page.goto(reverse("reports:sign", args=[case.pk]))
    where = field(page, "Where you reviewed it")
    expect(native_select(where)).to_have_value("")
    expect(page.locator(".ts-wrapper").get_by_text("At the laboratory").first).to_be_visible()
    pick(where, label="E2E-RS-9 · Reading room nine")
    expect(page.get_by_text(LOCATION)).to_have_count(0)
    fits("sign page with remote sites")
    field(page, "Your password").fill("not-the-password-4410")
    sign_button(page).click()
    expect(page.get_by_text("Incorrect password.")).to_be_visible()
    chosen = native_select(field(page, "Where you reviewed it"))
    expect(chosen).to_have_value(str(site.pk))
    field(page, "Your password").fill(PASSWORD)
    sign_button(page).click()
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    expect(page.get_by_text("Reviewed remotely", exact=True)).to_be_visible()
    expect(page.get_by_text(f"Remote site E2E-RS-9 ({case.number}-R1)")).to_be_visible()
    fits("version page of a remote signature")

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("catalog:remote-site-detail", args=[site.pk]))
    used = page.get_by_role("region", name="Used by")
    expect(used.get_by_role("rowheader", name=name_of(person))).to_be_visible()
    fits("used remote site record")
    page.goto(reverse("catalog:remote-site-list", query={"q": "E2E-RS-9"}))
    expect(page.get_by_text(name_of(person), exact=True)).to_be_visible()
    assert not problems, "\n".join(problems)
    assert not page.console_errors
