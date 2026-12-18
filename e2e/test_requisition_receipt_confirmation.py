"""A corrected receipt changes the confirmation staff can select on a held consultation."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_documentation import help_article, help_id, open_help
from test_requisition_confirmation import layout

from cases.tests.conftest import PASSWORD
from clients.models import ClientContact
from consultations.services import correct_receipt
from consultations.tests.arrivals import MARKING
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import *  # noqa: F403 - synthetic outside receipt
from consultations.tests.test_corrections import receipt_details
from histology.tests.helpers import accession_case
from requisitions.models import Decision
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import contact, raised

pytestmark = pytest.mark.django_db(transaction=True)


def test_corrected_receipt_requires_a_new_confirmation(
    page, view, consultation_args, accessioner, viewer_accessioner, reason
):
    case = accession_case(actor=accessioner, **consultation_args())
    sender = ClientContact.objects.create(
        client=case.client, name="Example referring office", phone="+000 555 0170"
    )
    issue = raised(accessioner, case, reason)
    earlier = contact(accessioner, issue, sender, result="confirmed")
    decision = reverse("requisitions:decide", args=[case.pk, issue.pk])
    sign_in(page, accessioner.username, PASSWORD)
    page.goto(decision)
    open_help(page)
    assert help_id(page) == "requisitions-decide"
    expect(help_article(page)).to_contain_text("If staff correct a received item")
    page.keyboard.press("Escape")
    pick(field(page, "Decision"), label="Relabelled")
    pick(field(page, "Client confirmation"), value=str(earlier.pk))
    field(page, "Decision note").fill("Example decision note.")
    correct_receipt(**receipt_details(viewer_accessioner, case))
    page.get_by_role("button", name="Record decision", exact=True).press("Enter")
    expect(page.get_by_role("main")).to_contain_text("Review the corrected received items")
    expect(field(page, "Decision note")).to_have_value("Example decision note.")
    choices = native_select(field(page, "Client confirmation"))
    expect(choices.locator(f"option[value='{earlier.pk}']")).to_have_count(0)
    expect(page.get_by_role("main")).not_to_contain_text(MARKING.strip())
    layout(page, view, "Decision after a received marking correction")
    assert not Decision.objects.exists()

    page.goto(reverse("requisitions:contact", args=[case.pk, issue.pk]))
    open_help(page)
    assert help_id(page) == "requisitions-contact"
    expect(help_article(page)).to_contain_text("corrections to any received item")
    page.keyboard.press("Escape")
    pick(field(page, "Method"), label="Phone")
    pick(field(page, "Result"), label="Client confirmed relabelling")
    pick(field(page, "Client participant"), label=sender.name)
    page.get_by_role("button", name="Record client contact", exact=True).press("Enter")
    expect(page.get_by_role("main")).to_contain_text("Client contact recorded.")
    current = issue.contacts.exclude(pk=earlier.pk).get()
    page.goto(decision)
    pick(field(page, "Decision"), label="Relabelled")
    pick(field(page, "Client confirmation"), value=str(current.pk))
    field(page, "Decision note").fill("Confirmed with the referring office.")
    page.get_by_role("button", name="Record decision", exact=True).press("Enter")
    expect(page.get_by_role("main")).to_contain_text("Decision recorded.")
    assert Decision.objects.get().confirmation_id == current.pk
    assert not page.console_errors
