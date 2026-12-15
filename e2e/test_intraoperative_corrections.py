"""Correct consultation facts without losing the reviewed attribution or material."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_intraoperative import _dialog, _submit
from test_report_delivery import _help

from cases.tests.conftest import PASSWORD
from cases.tests.conftest import accession_args as accession_args
from cases.tests.conftest import accessioner as accessioner
from cases.tests.conftest import clinic as clinic
from cases.tests.conftest import female as female
from cases.tests.conftest import formalin as formalin
from cases.tests.conftest import histotechnologist as histotechnologist
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import patient as patient
from cases.tests.conftest import punch as punch
from cases.tests.conftest import received as received
from cases.tests.conftest import routine as routine
from cases.tests.conftest import supervisor as supervisor
from cases.tests.conftest import surgical as surgical
from histology.tests.conftest import assistant as assistant
from histology.tests.conftest import he as he
from intraoperative.models import Kind
from intraoperative.tests.factories import correlation, receipt, result
from intraoperative.tests.test_material import corrected, links
from intraoperative.tests.test_material import two_blocks as two_blocks
from referrals import dispatch
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import sending
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case

pytestmark = pytest.mark.django_db(transaction=True)

RECEIPT = "Correct consultation receipt"
REASON = "Correct the synthetic consultation type."
RESULT = "Correct preliminary result"
REMOVE = "Remove these unavailable links from the corrected result"
WORDING = "Revised synthetic wording."


def test_recorded_receiver_in_searchable_picker(page, view, slide_case, signer, make_user):
    case, _ = slide_case
    original = make_user("saved-receiver", "billing", first_name="Initial Name")
    saved = receipt(signer, case, received_by_id=original.pk)
    original.first_name = "Changed Name"
    original.save(update_fields=["first_name"])
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("intraoperative:history", args=[case.pk]))
    dialog = _dialog(page, page.get_by_role("link", name=f"{RECEIPT} for consultation 1"), RECEIPT)
    receiver = field(dialog, "Received by")
    label = "Initial Name (recorded receiver)"
    expect(native_select(receiver)).to_have_value(str(original.pk))
    expect(dialog).to_contain_text(label)
    _help(page, "intraoperative-correct", "keep the recorded receiver", dialog=True)
    receiver.click()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/consultation-replacements/")
            and "q=Changed" in response.request.post_data
        )
    ) as search:
        dialog.locator(".ts-dropdown input.dropdown-input").filter(visible=True).fill("Changed")
    assert search.value.json()["results"] == []
    expect(dialog.get_by_role("option", name=label, exact=True)).to_have_count(1)
    expect(dialog).not_to_contain_text("Changed Name")
    page.keyboard.press("Escape")
    pick(receiver, str(signer.pk))
    expect(native_select(receiver)).to_have_value(str(signer.pk))
    dialog.get_by_role("button", name=RECEIPT, exact=True).press("Enter")
    expect(dialog).to_contain_text("This field is required.")
    expect(native_select(receiver)).to_have_value(str(signer.pk))
    expect(dialog).not_to_contain_text("Changed Name")
    pick(receiver, label=label)
    pick(field(dialog, "Consultation type"), Kind.TOUCH)
    field(dialog, "Reason").fill(REASON)
    _submit(dialog, RECEIPT)
    revised = saved.entry.receipts.get(revision=2)
    assert revised.kind == Kind.TOUCH and revised.received_by_id == original.pk
    assert revised.received_by_name == "Initial Name"
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_recorded_receiver_on_native_pages(page, slide_case, signer, make_user):
    case, _ = slide_case
    original = make_user("saved-receiver", "billing")
    saved = receipt(signer, case, received_by_id=original.pk)
    original.is_active = False
    original.save(update_fields=["is_active"])
    for number in range(21):
        make_user(f"receiver-{number:02}", "billing")
    page.set_viewport_size({"width": 360, "height": 800})
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("intraoperative:correct", args=[case.pk, saved.entry_id]))
    receiver = field(page, "Received by")
    expect(receiver).to_have_value(str(original.pk))
    field(page, "Consultation type").select_option(Kind.TOUCH)
    field(page, "Reason").fill(REASON)
    pager = page.get_by_role("navigation", name="Receivers pages")
    pager.get_by_role("button", name="Next page").press("Enter")
    expect(receiver).to_be_focused()
    expect(receiver).to_have_value(str(original.pk))
    expect(receiver.locator("option:checked")).to_have_text("saved-receiver (recorded receiver)")
    expect(field(page, "Reason")).to_have_value(REASON)
    receiver.select_option(str(signer.pk))
    pager.get_by_role("button", name="Previous page").press("Enter")
    expect(receiver).to_have_value(str(signer.pk))
    receiver.select_option(str(original.pk))
    page.get_by_role("button", name=RECEIPT, exact=True).press("Enter")
    revised = saved.entry.receipts.get(revision=2)
    assert revised.kind == Kind.TOUCH and revised.received_by_id == original.pk
    assert revised.reason == REASON
    assert not page.console_errors


def test_dispatched_block_and_slide_need_explicit_removal(
    page, view, two_blocks, signer, supervisor, outside
):
    case, first, second = two_blocks
    saved = receipt(signer, case, kind=Kind.FROZEN)
    prior = result(
        signer,
        saved,
        block_ids=[first.block_id, second.block_id],
        slide_ids=[first.pk, second.pk],
    )
    correlation(signer, prior)
    dispatch.send(**sending(supervisor, case, outside, second.block))
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("intraoperative:history", args=[case.pk]))
    dialog = _dialog(page, page.get_by_role("link", name=f"{RESULT} for consultation 1"), RESULT)
    expect(native_select(field(dialog, "Blocks"))).to_have_values([str(first.block_id)])
    expect(native_select(field(dialog, "Slides"))).to_have_values([str(first.pk)])
    confirm = field(dialog, REMOVE)
    expect(confirm).not_to_be_checked()
    expect(dialog).to_contain_text("Block A2, Slide A2-1. To keep these links, select Cancel.")
    _help(page, "intraoperative-result", REMOVE, dialog=True)
    reason = "Correct the synthetic material links."
    field(dialog, "Preliminary diagnosis").fill(WORDING)
    field(dialog, "Reason").fill(reason)
    dialog.get_by_role("button", name=RESULT, exact=True).press("Enter")
    expect(dialog).to_contain_text("Confirm removal of the listed links or cancel this correction.")
    expect(confirm).to_be_focused()
    expect(field(dialog, "Preliminary diagnosis")).to_have_value(WORDING)
    expect(field(dialog, "Reason")).to_have_value(reason)
    assert saved.entry.results.count() == 1
    confirm.press("Space")
    _submit(dialog, RESULT)
    panel = page.locator(f"#consultation-{saved.entry_id}")
    expect(panel).to_contain_text("Correlation needs review")
    expect(panel).to_contain_text(WORDING)
    expect(panel).not_to_contain_text("A2-1")
    assert saved.entry.results.get(revision=2).material_count == 2
    assert prior.materials.count() == 4
    assert not page.console_errors


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_change_of_type_requires_removal_even_without_material_pickers(page, slide_case, signer):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    prior = result(signer, saved, **links(slide))
    corrected(signer, saved, kind=Kind.GROSS)
    page.set_viewport_size({"width": 430, "height": 800})
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("intraoperative:result", args=[case.pk, saved.entry_id]))
    expect(field(page, "Blocks")).to_have_count(0)
    expect(field(page, "Slides")).to_have_count(0)
    expect(field(page, REMOVE)).not_to_be_checked()
    expect(page.get_by_text("Block A1, Slide A1-1.", exact=False)).to_be_visible()
    field(page, "Communication").select_option(str(prior.call_id))
    field(page, "Preliminary diagnosis").fill(WORDING)
    field(page, "Reason").fill(REASON)
    save = page.get_by_role("button", name=RESULT, exact=True)
    save.press("Enter")
    expect(field(page, "Preliminary diagnosis")).to_have_value(WORDING)
    expect(field(page, "Reason")).to_have_value(REASON)
    expect(field(page, "Communication")).to_have_value(str(prior.call_id))
    assert saved.entry.results.count() == 1
    field(page, REMOVE).press("Space")
    save.press("Enter")
    expect(page.get_by_text("Revisions of consultation 1", exact=True)).to_be_visible()
    assert prior.materials.count() == 2
    assert saved.entry.results.get(revision=2).material_count == 0
    assert not page.console_errors
