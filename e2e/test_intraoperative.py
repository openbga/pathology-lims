"""Consultation receipt, linked result and updated comparison in keyboard-opened forms."""

from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_report_addenda import check_layout

from cases.days import laboratory_zone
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
from histology.checking import record_checked, record_stained
from histology.microtomy import prepare_from_part
from histology.tests.conftest import assistant as assistant
from histology.tests.conftest import he as he
from intraoperative.models import Correlation, Entry, Kind
from intraoperative.tests.factories import conversation
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case

pytestmark = pytest.mark.django_db(transaction=True)

INTRAOPERATIVE_DIALOGS = {
    "intraoperative:receive",
    "intraoperative:correct",
    "intraoperative:result",
    "intraoperative:void",
    "intraoperative:correlate",
}


def _dialog(page, opener, title):
    opener.press("Enter")
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def _submit(dialog, title):
    dialog.get_by_role("button", name=title, exact=True).press("Enter")
    expect(dialog).to_be_hidden()


def _entry(page, case, number):
    entry = Entry.objects.get(case=case, number=number)
    return page.locator(f"#consultation-{entry.pk}"), entry


def test_consultation_pages(page, view, slide_case, signer, histotechnologist, he):
    case, frozen = slide_case
    part_id = frozen.part_id
    (touch,) = prepare_from_part(
        actor=histotechnologist,
        case_id=case.pk,
        part_id=part_id,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    record_stained(actor=histotechnologist, case_id=case.pk, slides=[touch.pk])
    record_checked(actor=histotechnologist, case_id=case.pk, slides=[touch.pk])
    instant = case.received_at + timedelta(seconds=5)
    calls = {
        False: conversation(signer, case, occurred_at=instant, read_back=False),
        True: conversation(signer, case, occurred_at=instant, read_back=True),
    }
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("cases:detail", args=[case.pk]))
    receive = "Record consultation receipt"
    opener = page.get_by_role("link", name=receive, exact=True)
    opened = _dialog(page, opener, receive)
    expect(field(opened, "Specimen part")).to_be_focused()
    page.keyboard.press("Escape")
    expect(opened).to_be_hidden()
    expect(opener).to_be_focused()

    entries = (
        (Kind.FROZEN, frozen.block_id, frozen.pk, False),
        (Kind.TOUCH, None, touch.pk, True),
        (Kind.GROSS, None, None, False),
    )
    for number, (kind, block, slide, read_back) in enumerate(entries, 1):
        opened = _dialog(page, opener, receive)
        pick(field(opened, "Specimen part"), str(part_id))
        pick(field(opened, "Consultation type"), kind)
        field(opened, "Received at").fill(
            instant.astimezone(laboratory_zone()).strftime("%Y-%m-%d %H:%M:%S")
        )
        field(opened, "Received at").press("Tab")
        receiver = field(opened, "Received by")
        receiver.click()
        opened.locator(".ts-dropdown input.dropdown-input").filter(visible=True).fill(
            signer.username
        )
        opened.get_by_role("option", name=signer.username, exact=True).click()
        _submit(opened, receive)
        panel, entry = _entry(page, case, number)
        expect(panel).to_contain_text(kind.label)
        assert page.url.endswith(f"#consultation-{entry.pk}")

        title = "Record preliminary result"
        report = _dialog(
            page, panel.get_by_role("link", name=f"{title} for consultation {number}"), title
        )
        expect(report.get_by_role("link", name="Record communication")).to_be_visible()
        field(report, "Preliminary diagnosis").fill(f"Synthetic preliminary wording {number}.")
        pick(field(report, "Was the preliminary diagnosis deferred?"), "no")
        pick(field(report, "Communication"), str(calls[read_back].pk))
        if block:
            pick(field(report, "Blocks"), str(block))
        if slide:
            pick(field(report, "Slides"), str(slide))
        _submit(report, title)
        expect(panel).to_contain_text(f"Synthetic preliminary wording {number}.")
        expect(panel.get_by_text("Yes" if read_back else "No", exact=True).last).to_be_visible()
        opener = page.get_by_role("link", name=receive, exact=True)

    check_layout(page, view, "Intraoperative consultation history", primary=opener)
    page.goto(reverse("histology:slides", args=[case.pk]))
    expect(page.locator(f"#block-{frozen.block_id}")).to_contain_text("Frozen")
    page.goto(reverse("intraoperative:history", args=[case.pk]))
    panel, entry = _entry(page, case, 3)
    correlate = "Record correlation"
    control = panel.get_by_role("link", name=f"{correlate} for consultation 3")
    review = _dialog(page, control, correlate)
    expect(review).to_contain_text("Synthetic preliminary wording 3.")
    expect(review).to_contain_text("Dermatofibroma.")
    outcome = field(review, "Correlation outcome")
    expect(outcome).to_be_focused()
    expect(native_select(outcome)).to_have_value("")
    pick(outcome, "minor")

    another = page.context.new_page()
    another.goto(reverse("intraoperative:history", args=[case.pk]))
    other_panel, _ = _entry(another, case, 3)
    title = "Correct preliminary result"
    change = _dialog(
        another, other_panel.get_by_role("link", name=f"{title} for consultation 3"), title
    )
    field(change, "Preliminary diagnosis").fill("Revised synthetic preliminary wording.")
    field(change, "Reason").fill("The recorded synthetic wording was corrected.")
    _submit(change, title)
    another.close()

    review.get_by_role("button", name=correlate, exact=True).press("Enter")
    expect(review).to_contain_text("This consultation or case changed.")
    expect(review).to_contain_text("Revised synthetic preliminary wording.")
    expect(native_select(outcome)).to_have_value("minor")
    expect(review.get_by_role("button", name=correlate, exact=True)).to_have_count(0)
    assert not Correlation.objects.filter(entry=entry).exists()
    page.keyboard.press("Escape")
    discard = page.get_by_role("dialog", name="Discard unsaved changes?")
    discard.get_by_role("button", name="Discard changes", exact=True).click()
    expect(review).to_be_hidden()
    expect(control).to_be_focused()

    review = _dialog(page, control, correlate)
    expect(native_select(field(review, "Correlation outcome"))).to_have_value("")
    pick(field(review, "Correlation outcome"), "major")
    _submit(review, correlate)
    expect(panel).to_contain_text("Major discrepancy")
    expect(panel).to_contain_text("Preliminary result 2")
    historical, _ = _entry(page, case, 2)
    change = _dialog(
        page,
        historical.get_by_role("link", name="Correct consultation receipt for consultation 2"),
        "Correct consultation receipt",
    )
    expect(change).to_contain_text("Touch preparation")
    change.get_by_role("button", name="Close form", exact=True).click()
    expect(change).to_be_hidden()

    void = _dialog(
        page,
        historical.get_by_role("link", name="Void consultation 2"),
        "Void consultation",
    )
    field(void, "Reason").fill("The synthetic entry was recorded in error.")
    _submit(void, "Void consultation")
    expect(historical).to_contain_text("Voided")
    expect(page.get_by_text("Revisions of consultation 2", exact=True)).to_be_visible()
    assert page.console_errors == []
