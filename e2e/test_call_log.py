"""Follow a significant finding and a proxy communication at desk and phone widths."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import switch_to
from test_keyboard_focus import assert_focus_ring
from test_requisition_queues import check_help, check_layout

from accounts.models import User
from cases.seed import demo_cases
from clients.services import add_contact
from reports import calls
from reports.call_forms import _finding_label
from reports.call_lookups import contact_label, speaker_label
from reports.call_models import CallEntry, CallKind
from reports.seed import EXAMPLE
from reports.tests.test_call_history import recording

pytestmark = pytest.mark.django_db(transaction=True)

LONG_NAME = "Synthetic Staff Contact With Many Names for the Demonstration Directory"
DESCRIPTION = "Distinguish this synthetic finding from the other case entries."
MESSAGE = "Discussed the synthetic finding with the ordering office."


def open_action(page, view, action, help_id, where=None):
    trigger = (where or page).get_by_role("link", name=re.compile(f"^{action}"))
    assert_focus_ring(trigger)
    trigger.click(trial=True)
    trigger.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text(action)
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    check_layout(page, view, action)
    check_help(page, help_id, dialog)
    return dialog, trigger


def submit(dialog, action):
    dialog.get_by_role("button", name=action, exact=True).press("Enter")


def test_flag_record_correct_void_and_retract(page: Page, demo, view: View):
    case = demo_cases([EXAMPLE])[EXAMPLE]
    author = User.objects.get(username="demo_pathologist")
    recorder = User.objects.get(username="demo_client_services")
    contact = add_contact(
        actor=recorder, client_id=case.client_id, name=LONG_NAME, email="call-desk@example.invalid"
    )
    log = reverse("reports:call_log", args=[case.pk])
    sign_in(page, author.username, demo.password)
    page.goto(reverse("signout:case", args=[case.pk]))
    launch = page.get_by_role("link", name="Call log", exact=True)
    if not launch.is_visible():
        page.get_by_role("button", name="More", exact=True).click()
    launch.press("Enter")
    expect(page).to_have_url(re.compile(re.escape(log) + "$"))
    check_help(page, "reports-call-log")
    check_layout(page, view, "Call log")

    action = "Flag significant finding"
    dialog, trigger = open_action(page, view, action, "reports-finding-raise")
    dialog.get_by_role("link", name="Cancel", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.press("Enter")
    expect(field(dialog, "Finding description")).to_be_focused()
    field(dialog, "Finding description").fill(DESCRIPTION)
    submit(dialog, action)
    expect(dialog).to_be_hidden()

    flag = CallEntry.objects.get(case=case, description=DESCRIPTION)
    finding = page.get_by_role("heading", name=f"Finding {flag.sequence}", exact=True).locator("..")
    expect(finding).to_contain_text("Outstanding")

    switch_to(page, recorder.username, demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("button", name="More", exact=True).press("Enter")
    page.get_by_role("link", name="Call log", exact=True).press("Enter")

    action = "Record communication"
    dialog, _ = open_action(page, view, action, "reports-call-record")
    label = _finding_label(
        {
            "sequence": flag.sequence,
            "description": flag.description,
            "recorded_at": flag.recorded_at,
        }
    )
    pick(field(dialog, "About"), label=label)
    pick(field(dialog, "Told by"), label=speaker_label(author))
    pick(field(dialog, "Client contact told"), label=contact_label(contact))
    pick(field(dialog, "Method"), label="Phone")
    field(dialog, "Use the finding’s exact flag time").check()
    field(dialog, "What was communicated").fill(MESSAGE)
    submit(dialog, action)
    expect(field(dialog, "Read back")).to_be_focused()
    expect(field(dialog, "What was communicated")).to_have_value(MESSAGE)
    expect(native_select(field(dialog, "Client contact told"))).to_have_value(str(contact.pk))
    pick(field(dialog, "Read back"), label="No")
    submit(dialog, action)
    expect(dialog).to_be_hidden()
    expect(finding).to_contain_text("Communication recorded")
    call = CallEntry.objects.get(kind=CallKind.RECORDED, finding=flag)
    assert call.speaker == author and call.recorded_by == recorder
    assert call.occurred_at == flag.recorded_at
    row = page.locator(".vr-history-item").filter(has_text=MESSAGE).first
    expect(row).to_contain_text(LONG_NAME)
    check_layout(page, view, "Recorded communication")

    action = "Correct communication"
    dialog, _ = open_action(page, view, action, "reports-call-correct", where=row)
    field(dialog, "Reason").fill("The synthetic communication was in person.")
    pick(field(dialog, "Method"), label="In person")
    submit(dialog, action)
    expect(dialog).to_be_hidden()
    corrected = CallEntry.objects.get(supersedes=call)
    assert corrected.occurred_at == call.occurred_at
    expect(row).to_contain_text("In person")

    action = "Void communication"
    dialog, _ = open_action(page, view, action, "reports-call-void", where=row)
    field(dialog, "Reason").fill("The synthetic communication belonged elsewhere.")
    submit(dialog, action)
    expect(dialog).to_be_hidden()
    expect(finding).to_contain_text("Outstanding")

    switch_to(page, author.username, demo.password)
    page.goto(log)
    action = "Retract finding"
    dialog, _ = open_action(page, view, action, "reports-finding-retract", where=finding)
    field(dialog, "Reason").fill("The synthetic flag was entered in error.")
    submit(dialog, action)
    expect(dialog).to_be_hidden()
    expect(finding).to_have_count(0)
    assert CallEntry.objects.get(supersedes=flag).kind == CallKind.RETRACTED

    for index in range(12):
        calls.record_call(**recording(recorder, case, contact, message=f"Synthetic note {index}."))
    page.reload()
    check_layout(page, view, "Long call history")
    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({**view.viewport, "width": width})
            check_layout(page, view, f"Long call history at {width} px")
    expect(page.locator(".vr-history-item").filter(has_text="Synthetic note")).to_have_count(12)
    assert page.console_errors == []
