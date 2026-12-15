"""Consultation receipt, linked result and updated comparison in keyboard-opened forms."""

from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import check_direct_form_dialog, field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_diagnosis import editor, thumb
from test_documentation import help_id
from test_report_addenda import check_layout
from test_sign_out import sign_button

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
from intraoperative.tests.factories import conversation, correlation, receipt, result
from intraoperative.tests.test_material import voided
from reports.rules import NOT_ALLOWED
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


def test_ready_consultation_sign_out_action(page, view, slide_case, signer):
    case, _ = slide_case
    arrived = receipt(signer, case)
    correlation(signer, result(signer, arrived))
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("reports:sign", args=[case.pk]))

    main = page.get_by_role("main")
    history = main.get_by_role("region", name="Intraoperative consultations", exact=True)
    expect(history).to_contain_text("Agreement")
    expect(field(main, "Your password")).to_be_visible()
    submit = sign_button(page)
    expect(submit).to_be_enabled()
    expect(submit).to_have_attribute("type", "submit")
    check_layout(page, view, "Intraoperative sign-out", primary=submit)
    expect(main.locator(".btn-primary")).to_have_count(1)

    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({"width": width, "height": view.viewport["height"]})
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            assert page.evaluate("window.scrollY") > 0
            expect(submit).to_have_css("position", "fixed")
            thumb(submit, page.viewport_size, "Sign out")
            expect(submit).to_be_in_viewport()
            submit.click(trial=True)
    else:
        expect(submit).to_have_css("position", "static")
        submit.scroll_into_view_if_needed()
        expect(submit).to_be_in_viewport()

    assert page.console_errors == []


def test_frozen_block_in_change_diagnosis_and_blocked_sign_out(
    page, view, slide_case, signer, assistant
):
    case, slide = slide_case
    arrived = receipt(signer, case, kind=Kind.FROZEN)
    result(signer, arrived, block_ids=[slide.block_id], slide_ids=[slide.pk])
    sign_in(page, signer.username, PASSWORD)
    review_url = reverse("signout:case", args=[case.pk])
    page.goto(review_url)
    change = page.get_by_role("link", name="Change the diagnosis of part A", exact=True)
    change.press("Enter")
    dialog = editor(page, f"Change the diagnosis of {case.number}")
    specimens = dialog.get_by_role("region", name="Specimen parts", exact=True)
    blocks = specimens.locator("dt:text-is('Blocks') + dd")
    expect(blocks).to_contain_text("A1 Frozen")
    expect(blocks.get_by_text("Frozen", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Frozen", exact=True)).to_have_count(1)
    expect(dialog.locator(":focus")).to_be_visible()

    dialog.locator("[data-vr-documentation-toggle]").press("Enter")
    help_drawer = page.locator("#vr-documentation")
    expect(help_drawer).to_be_visible()
    assert help_id(page) == "signout-diagnosis"
    help_drawer.locator("summary").get_by_text("Beside the form", exact=True).click()
    expect(help_drawer.locator("#vr-help-ref").get_by_text("Frozen", exact=True)).to_be_visible()
    help_drawer.get_by_role("button", name="Close documentation", exact=True).press("Enter")

    voided(signer, arrived)
    page.goto(review_url)
    change.press("Enter")
    expect(blocks).to_contain_text("A1")
    expect(dialog.get_by_text("Frozen", exact=True)).to_have_count(0)

    page.context.clear_cookies()
    sign_in(page, assistant.username, PASSWORD)
    page.goto(reverse("reports:sign", args=[case.pk]))
    main = page.get_by_role("main")
    expect(main.locator(".vr-page-intro")).to_have_text(
        "Check the report and copy recipients. "
        "Resolve the items under Cannot sign yet before signing."
    )
    notice = main.get_by_role("alert").filter(has_text="Cannot sign yet")
    expect(notice).to_contain_text(NOT_ALLOWED)
    expect(field(main, "Your password")).to_have_count(0)
    expect(main.get_by_role("button", name="Sign out", exact=True)).to_have_count(0)
    expect(main.get_by_role("link", name="Cancel", exact=True)).to_be_visible()
    check_layout(page, view, "Blocked sign-out")
    assert page.console_errors == []


def test_direct_consultation_dialogs(page, view, slide_case, signer, settings):
    settings.TIME_ZONE = "UTC"
    case, _ = slide_case
    instant = (case.received_at + timedelta(minutes=1)).replace(second=30, microsecond=0)
    pending = receipt(signer, case, received_at=instant)
    reported = receipt(signer, case, received_at=instant + timedelta(seconds=1))
    call = conversation(signer, case, occurred_at=instant + timedelta(seconds=2))
    result(signer, reported, call_id=call.pk)
    sign_in(page, signer.username, PASSWORD)

    history = reverse("intraoperative:history", args=[case.pk])
    actions = (
        ("receive", "Record consultation receipt", None),
        ("correct", "Correct consultation receipt", pending.entry_id),
        ("result", "Record preliminary result", pending.entry_id),
        ("void", "Void consultation", pending.entry_id),
        ("correlate", "Record correlation", reported.entry_id),
    )
    for action, title, entry_id in actions:
        args = [case.pk] if entry_id is None else [case.pk, entry_id]
        destination = history if entry_id is None else f"{history}#consultation-{entry_id}"
        check_direct_form_dialog(
            page,
            reverse(f"intraoperative:{action}", args=args),
            title=title,
            destination=destination,
            primary=title,
        )

    assert Entry.objects.filter(case=case).count() == 2
    assert pending.entry.receipts.count() == reported.entry.receipts.count() == 1
    assert not pending.entry.results.exists()
    assert reported.entry.results.count() == 1
    assert not Correlation.objects.filter(entry__case=case).exists()
    assert page.console_errors == []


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


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_native_phone_receipt_and_review_actions(
    page, slide_case, signer, histotechnologist, make_user, settings
):
    settings.TIME_ZONE = "UTC"
    case, frozen = slide_case
    for number in range(21):
        make_user(f"native-receiver-{number:02}", "billing")
    later_receiver = make_user("zz-native-receiver", "histotechnologist")
    instant = (case.received_at + timedelta(minutes=1)).replace(second=30, microsecond=0)
    clock = instant.astimezone(laboratory_zone()).strftime("%Y-%m-%dT%H:%M:%S")
    call = conversation(signer, case, occurred_at=instant, read_back=False)

    page.set_viewport_size({"width": 360, "height": 800})
    sign_in(page, signer.username, PASSWORD)
    page.goto(reverse("cases:detail", args=[case.pk]))
    receive = "Record consultation receipt"
    page.get_by_role("link", name=receive, exact=True).press("Enter")
    receiver = field(page, "Received by")
    expect(receiver).to_have_value("")
    expect(receiver.locator("option", has_text=later_receiver.username)).to_have_count(0)
    field(page, "Specimen part").select_option(str(frozen.part_id))
    field(page, "Consultation type").select_option(Kind.FROZEN)
    field(page, "Received at").fill(clock)
    receiver.select_option(str(histotechnologist.pk))

    pager = page.get_by_role("navigation", name="Receivers pages")
    pager.get_by_role("button", name="Next page").press("Enter")
    expect(receiver).to_be_focused()
    expect(receiver).to_have_value(str(histotechnologist.pk))
    receiver.select_option(str(later_receiver.pk))
    pager.get_by_role("button", name="Previous page").press("Enter")
    expect(receiver).to_have_value(str(later_receiver.pk))
    expect(field(page, "Received at")).to_have_value(clock)
    expect(field(page, "Consultation type")).to_have_value(Kind.FROZEN)
    assert not Entry.objects.filter(case=case).exists()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

    field(page, "Specimen part").select_option("")
    page.get_by_role("button", name=receive, exact=True).press("Enter")
    expect(page.get_by_text("This field is required.", exact=True)).to_be_visible()
    expect(receiver).to_have_value(str(later_receiver.pk))
    expect(field(page, "Received at")).to_have_value(clock)
    field(page, "Specimen part").select_option(str(frozen.part_id))
    page.get_by_role("button", name=receive, exact=True).press("Enter")
    panel, entry = _entry(page, case, 1)
    initial = entry.receipts.get()
    assert initial.received_by == later_receiver and initial.recorded_by == signer

    correct = "Correct consultation receipt"
    panel.get_by_role("link", name=f"{correct} for consultation 1").press("Enter")
    expect(receiver).to_have_value(str(later_receiver.pk))
    receiver.select_option(str(histotechnologist.pk))
    field(page, "Reason").fill("The synthetic receiver was corrected.")
    page.get_by_role("button", name=correct, exact=True).press("Enter")
    assert entry.receipts.get(revision=2).received_by == histotechnologist

    report = "Record preliminary result"
    wording = "Synthetic preliminary result for the native form."
    panel.get_by_role("link", name=f"{report} for consultation 1").press("Enter")
    expect(
        page.get_by_text("at least one eligible slide from each block", exact=False)
    ).to_be_visible()
    field(page, "Preliminary diagnosis").fill(wording)
    field(page, "Was the preliminary diagnosis deferred?").select_option("no")
    field(page, "Communication").select_option(str(call.pk))
    field(page, "Blocks").select_option(str(frozen.block_id))
    field(page, "Slides").select_option(str(frozen.pk))
    page.get_by_role("button", name=report, exact=True).press("Enter")
    expect(panel).to_contain_text(wording)

    correlate = "Record correlation"
    panel.get_by_role("link", name=f"{correlate} for consultation 1").press("Enter")
    expect(field(page, "Correlation outcome")).to_have_value("")
    field(page, "Correlation outcome").select_option("agreement")
    page.get_by_role("button", name=correlate, exact=True).press("Enter")
    expect(panel).to_contain_text("Agreement")

    void = "Void consultation"
    panel.get_by_role("link", name="Void consultation 1").press("Enter")
    field(page, "Reason").fill("The synthetic consultation was voided.")
    page.get_by_role("button", name=void, exact=True).press("Enter")
    expect(panel).to_contain_text("Voided")
    assert entry.receipts.get(revision=3).voided
    assert len(page.console_errors) == 0
