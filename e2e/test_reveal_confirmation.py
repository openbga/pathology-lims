"""Confirm it is you before the first reveal of patient information (core.reveal_confirmation), in
the browser: the administrator turns the rule on from Security settings in the form dialog, with a
reason; a pathologist who holds Can view patient information confirms with their password on the
confirmation page and returns to the page they came from, at desktop and phone widths in both
themes. The reveal itself arrives with the first patient record (docs/safeguards.md)."""

import re

import pytest
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect

from core.models import AuditEvent, RevealConfirmationRule

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "e2e-reveal-password-4471!"
OVERFLOW = "() => document.documentElement.scrollWidth - window.innerWidth"


def test_admin_asks_staff_to_confirm_before_the_first_reveal(page: Page, demo):
    sign_in(page, "demo_admin", demo.password)
    page.goto("/lab/security/")
    panel = page.get_by_role("region", name="Revealing patient information")
    expect(panel).to_contain_text("Not asked")
    panel.get_by_role("link", name=re.compile("^Edit")).click()
    dialog = page.get_by_role(
        "dialog", name="Edit confirmation before revealing patient information"
    )
    expect(dialog).to_be_visible()
    dialog.get_by_label("Confirm it is you before the first reveal in a session").check()
    field(dialog, "Reason").fill("Shared workstations at the grossing bench.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(
        page.get_by_text("Confirmation before revealing patient information saved.")
    ).to_be_visible()
    expect(panel).to_contain_text("Asked once in each session")
    expect(page.get_by_role("main")).to_contain_text("Shared workstations at the grossing bench.")
    assert RevealConfirmationRule.objects.get(pk=1).first_reveal
    assert AuditEvent.objects.filter(action="lab.reveal_confirmation_changed").count() == 1
    assert page.console_errors == []


@pytest.mark.confirmation
def test_a_pathologist_confirms_with_the_password_and_returns(page: Page, demo, view):
    from django.contrib.auth.models import Permission

    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    person = make_user("e2e_reveal_pathologist", PASSWORD, "pathologist")
    person.user_permissions.add(
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    sign_in(page, person.username, PASSWORD)
    page.goto("/account/confirm-reveal/?next=/clients/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Confirm it is you")
    assert page.evaluate(OVERFLOW) <= 0
    main = page.get_by_role("main")
    main.get_by_label("Your password").fill("not-the-password-0000")
    main.get_by_role("button", name="Confirm", exact=True).click()
    expect(page).to_have_url(re.compile(r"/account/confirm-reveal/"))
    expect(main.get_by_label("Your password")).to_be_visible()
    main.get_by_label("Your password").fill(PASSWORD)
    main.get_by_role("button", name="Confirm", exact=True).click()
    expect(page).to_have_url(re.compile(r"/clients/$"))
    expect(
        page.get_by_text("You can reveal patient information until this session ends")
    ).to_be_visible()
    # Confirmed for this session: the page goes straight back.
    page.goto("/account/confirm-reveal/?next=/clients/")
    expect(page).to_have_url(re.compile(r"/clients/$"))
    assert page.console_errors == []
