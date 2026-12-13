"""Original receipt, validation and guarded access at phone and desktop widths."""

import re
from datetime import date

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_marker_setup import check_help, check_layout, open_form
from test_phone_layout import check
from test_send_outs import new_material

from accounts.models import User
from attachments.tests.conftest import PDF
from catalog.models import SexValue
from core.models import RevealConfirmationRule
from custody.services import create_location
from emergency.tests.test_case_moves_and_cancellations import move
from patients.models import Patient
from patients.services import create_patient
from referrals.directory import create_laboratory
from referrals.dispatch import send
from referrals.models import Source
from referrals.tests.test_dispatch import sending

pytestmark = pytest.mark.django_db(transaction=True)
RECEIVE = "Receive original report"
REVIEW = "Review original after patient move"
WITHDRAW = "Withdraw original"
NUMBER = "  00002-EXAMPLE  "


@pytest.fixture
def original_send_out(demo):
    case, blocks = new_material("E2E-ORIGINAL-RECEIPT")
    supervisor = User.objects.get(username="demo_supervisor")
    place = create_location(
        actor=supervisor, code="ORIG-QUAY", name="Example Quay", kind="external"
    )
    lab = create_laboratory(
        actor=supervisor,
        code="ORIG-LAB",
        name="Example Silverwood Laboratory",
        address="8 Synthetic Quay\nExample Region",
        location_revision_id=place.revisions.get().pk,
    ).revisions.get()
    return send(**sending(supervisor, case, lab, blocks[0]))


def target_for_move(actor):
    target = create_patient(
        actor=actor,
        family_name="Examplemove",
        given_names="Synthetic",
        birth_date=date(1990, 1, 1),
        sex=SexValue.objects.order_by("pk").first(),
    )
    return Patient.objects.get(pk=target.pk)


def upload(dialog):
    field(dialog, "Original PDF").set_input_files(
        {"name": "example.pdf", "mimeType": "application/pdf", "buffer": PDF}
    )


def test_receipt_and_withdrawal_use_shared_controls(page, demo, view, original_send_out):
    sent = original_send_out
    scope = [sent.case_id, sent.pk]
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("referrals:dispatch-detail", args=scope))
    check_layout(page, view, "send-out original reports link")
    page.get_by_role("link", name="Original reports", exact=True).press("Enter")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_text("No original reports received")).to_be_visible()
    check_help(page, page, "referrals-source-history", "Find a receipt")
    dialog = open_form(page, RECEIVE)
    expect(field(dialog, "Report number")).to_be_focused()
    check_layout(page, view, "original receipt dialog")
    check_help(page, dialog, "referrals-source-upload", "Record an original")
    expect(dialog.get_by_text("Example Silverwood Laboratory", exact=True)).to_be_visible()
    field(dialog, "Report number").fill(NUMBER)
    field(dialog, "Performing laboratory codes").fill("ORIG-LAB")
    button = dialog.get_by_role("button", name=RECEIVE, exact=True)
    button.press("Enter")
    expect(field(dialog, "Original PDF")).to_be_focused()
    expect(field(dialog, "Report number")).to_have_value("")
    expect(field(dialog, "Performing laboratory codes")).to_have_value("ORIG-LAB")
    field(dialog, "Report number").fill(NUMBER)
    upload(dialog)
    expect(dialog.locator("[data-vr-file-name]")).to_have_count(0)
    button.press("Enter")
    expect(dialog).to_be_hidden()

    latest = page.get_by_role("region", name="Original 1", exact=True)
    expect(latest.get_by_text("Current", exact=True)).to_be_visible()
    expect(latest.get_by_text("8 Synthetic Quay", exact=False)).to_be_visible()
    check_layout(page, view, "original report history")
    assert NUMBER not in page.locator("body").inner_text()
    with page.expect_download() as delivered:
        latest.get_by_role("link", name="Download original PDF").press("Enter")
    assert re.fullmatch(r"attachment-\d+\.pdf", delivered.value.suggested_filename)
    dialog = open_form(page, WITHDRAW)
    expect(field(dialog, "Reason")).to_be_focused()
    field(dialog, "Reason").fill("Synthetic withdrawal.")
    dialog.get_by_role("button", name=WITHDRAW, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(latest.get_by_text("The latest original was withdrawn.", exact=False)).to_be_visible()
    expect(latest.get_by_text("Synthetic withdrawal.", exact=True)).to_be_visible()
    assert page.console_errors == []


@pytest.mark.confirmation
def test_reveal_confirmation_and_review_after_move(page, demo, original_send_out):
    sent = original_send_out
    scope = [sent.case_id, sent.pk]
    actor = User.objects.get(username="demo_supervisor")
    page.set_viewport_size({"width": 390, "height": 844})
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("referrals:source-history", args=scope))
    dialog = open_form(page, RECEIVE)
    field(dialog, "Report number").fill(NUMBER)
    field(dialog, "Performing laboratory codes").fill("ORIG-LAB")
    upload(dialog)
    dialog.get_by_role("button", name=RECEIVE, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    move(actor, sent.case_id, target_for_move(actor))
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    page.reload()
    latest = page.get_by_role("region", name="Original 1", exact=True)
    expect(latest.get_by_text("Review needed after patient move", exact=True)).to_be_visible()
    latest.get_by_role("button", name="Reveal report number").press("Enter")
    expect(page.get_by_role("heading", name="Confirm it is you", level=1)).to_be_visible()
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Confirm", exact=True).press("Enter")
    expect(latest.get_by_role("button", name="Reveal report number")).to_be_visible()
    assert NUMBER not in page.locator("body").inner_text()
    latest.get_by_role("button", name="Reveal report number").press("Enter")
    expect(page.get_by_role("heading", name="Report number", level=1)).to_be_visible()
    assert page.locator("bdi[data-vr-forget]").text_content() == NUMBER
    problems = []
    check(page, "original number reveal", problems)
    assert not problems, "\n".join(problems)
    page.get_by_role("link", name="Back to Original reports").press("Enter")
    dialog = open_form(page, REVIEW)
    check_help(page, dialog, "referrals-source-review", "Compare the original with the case")
    field(dialog, "Reason").fill("Compared the synthetic original with the current case.")
    field(dialog, "I checked the PDF against the patient now on this case.").press("Space")
    dialog.get_by_role("button", name=REVIEW, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(latest.get_by_text("Reviewed after patient move", exact=True)).to_be_visible()
    assert Source.objects.get(dispatch=sent).reviews.filter(actor=actor).count() == 1
    assert page.console_errors == []
