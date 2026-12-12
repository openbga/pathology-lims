"""Read a frozen call log on the protected report document at desktop and phone widths."""

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect
from test_report_addenda import check_layout

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_protected_report_wraps_its_frozen_call_log_and_clears_it_on_leave(
    page: Page, demo, view: View
):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from core.lab_profile import save_call_log_placement
    from core.models import CallLogPlacement
    from reports import calls
    from reports.tests.conftest import sign
    from reports.tests.test_amendment_contacts import person
    from reports.tests.test_call_history import recording

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    author = User.objects.get(username="demo_pathologist")
    admin = User.objects.get(username="demo_admin")
    recipient = person(case.client, "Demonstration Ψ" + "Δ" * 140, site=case.site)
    message = "Demonstration message.\nÉchantillon    Образец\n" + "Ж" * 300 + "\nMessage ends."
    save_call_log_placement(
        actor=admin,
        placement=CallLogPlacement.BEFORE_SIGNATURE,
        reason="Print this demonstration conversation before the signature.",
    )
    calls.record_call(**recording(author, case, recipient, message=message))
    issued = sign(author, case, password=demo.password)

    sign_in(page, author.username, demo.password)
    response = page.goto(reverse("reports:version", args=[issued.number]))
    assert response.status == 200 and "no-store" in response.headers["cache-control"]
    log = page.get_by_role("region", name="Call log", exact=True)
    expect(log).to_have_count(1)
    expect(log).to_be_visible()
    expect(log).to_contain_text(recipient.name)
    expect(log).to_contain_text("Phone")
    expect(log).to_contain_text("No")
    wording = log.get_by_text("Message ends.", exact=False)
    assert wording.text_content() == message
    expect(wording).to_have_css("white-space", "break-spaces")
    assert log.evaluate("(element) => element.scrollWidth <= element.clientWidth")
    check_layout(page, view, "Signed report call log")
    assert "Message ends." not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    assert page.console_errors == []

    page.evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    expect(log).to_have_count(0)
    expect(page.get_by_role("main")).not_to_contain_text(recipient.name)
