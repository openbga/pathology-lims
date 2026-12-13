"""Availability follows the sent identifier through real staff workspaces."""

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_phone_layout import PHONES, check
from test_stations import example

from accounts.models import User
from custody.models import Location
from custody.tests.helpers import location
from histology.services import add_blocks
from referrals import directory, dispatch, returns
from referrals.tests.test_dispatch import scanning, sending
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db(transaction=True)


def sent_material_setup():
    actor = User.objects.get(username="demo_supervisor")
    case = example(1)
    part = case.parts.get(sequence=1)
    block, sibling = add_blocks(
        actor=actor,
        case_id=case.pk,
        part_id=part.pk,
        first_number=2,
        blocks=["Synthetic send-out", "Synthetic sibling"],
    )
    inside = Location.objects.get(code="DEMO-GROSS").revisions.get()
    destination = location(actor, "SEND-TEST", "external")
    laboratory = directory.create_laboratory(
        actor=actor,
        code="SEND-TEST",
        name="Synthetic return laboratory",
        address="Example street, Example region, Exampleland",
        location_revision_id=destination.revisions.get().pk,
    ).revisions.get()
    return actor, case, block, sibling, inside, laboratory


def test_stale_check_then_return(page, sign_in_as, view):
    sign_in_as("supervisor")
    actor, case, block, sibling, inside, laboratory = sent_material_setup()
    label = f"{case.number}-A{block.number}"
    path = reverse("stations:check", kwargs=target(case, "embedding", block))
    sibling_url = reverse("stations:check", kwargs=target(case, "embedding", sibling))
    page.goto(path)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    identifier = field(page, "Identifier")
    expect(identifier).to_be_focused()
    send_out = dispatch.send(**sending(actor, case, laboratory, block))
    identifier.fill(label)
    identifier.press("Enter")
    main = page.locator("main")
    expect(main).to_contain_text("Out on a send-out")
    expect(main).to_contain_text("Record its return before verifying it")
    expect(main).to_contain_text("Work changed")
    expect(main).not_to_contain_text(laboratory.name)
    expect(page.get_by_role("button", name="Verify identifier", exact=True)).to_have_count(0)
    expect(main.locator("#scan-form")).to_have_count(0)
    expect(main).not_to_contain_text("No slides recorded")
    if view.phone:
        problems = []
        for phone in PHONES:
            page.set_viewport_size(phone)
            check(page, "Out on a send-out", problems)
        page.set_viewport_size(view.viewport)
        assert not problems, problems
    open_help(page)
    assert help_id(page) == "stations-embedding"
    expect(page.locator("#vr-documentation")).to_contain_text("Send-out availability")
    page.get_by_role("button", name="Close documentation").press("Enter")

    page.goto(sibling_url)
    expect(field(page, "Identifier")).to_be_focused()
    expect(main).not_to_contain_text("Out on a send-out")
    returns.scan(**scanning(actor, send_out, inside))
    page.goto(path)
    expect(identifier).to_be_focused()
    identifier.fill(label)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    expect(identifier).to_be_focused()
    assert not page.console_errors


def test_custody_pages_without_javascript(browser, browser_context_args, demo):
    actor, case, block, _, inside, laboratory = sent_material_setup()
    args = (case.pk, "block", block.pk)
    handling = reverse("custody:handover", args=args)
    history = reverse("custody:history", args=args)
    sent = dispatch.send(**sending(actor, case, laboratory, block))
    with browser.new_context(**browser_context_args, java_script_enabled=False) as context:
        page = context.new_page()
        sign_in(page, actor.username, demo.password)
        page.goto(handling)
        expect(page.locator("main")).to_contain_text("Out on a send-out")
        expect(page.locator("main input[name=token]")).to_have_count(0)
        expect(page.get_by_role("button", name="Record handling", exact=True)).to_have_count(0)
        page.get_by_role("link", name="Back to custody history").press("Enter")
        expect(page).to_have_url(history)
        expect(page.get_by_role("region", name="Recorded events")).to_contain_text("Sent")
        returns.scan(**scanning(actor, sent, inside))
        page.reload()
        expect(page.get_by_role("link", name="Record handling", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Correct handling", exact=True)).to_have_count(0)
        expect(page.get_by_role("region", name="Recorded events")).to_contain_text("Returned")
