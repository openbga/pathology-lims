"""Follow a significant finding and a proxy communication at desk and phone widths."""

import re
from urllib.parse import parse_qs, urlsplit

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
from clients.models import ClientContact
from clients.services import add_contact
from core.models import AccessRecord
from reports import calls
from reports.call_forms import _finding_label
from reports.call_lookups import clinician_label, contact_label, speaker_label
from reports.call_models import CallEntry, CallKind
from reports.call_selectors import available_affiliations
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


def lookup_response(response, name, query, page_number):
    request = response.request
    parsed = urlsplit(request.url)
    values = parse_qs(request.post_data or parsed.query)
    return (
        parsed.path == reverse("lookup", args=[name])
        and values.get("q") == [query]
        and values.get("page") == [str(page_number)]
    )


def assert_private_lookup(response, case, query, page_number=1):
    request = response.request
    assert response.ok
    assert request.method == "POST"
    assert not urlsplit(request.url).query
    assert request.header_value("x-csrftoken")
    assert parse_qs(request.post_data) == {
        "case": [str(case.pk)],
        "q": [query],
        "page": [str(page_number)],
    }


def pick_private(control, name, label, case):
    query = label.split()[0]
    with control.page.expect_response(lambda r: lookup_response(r, name, query, 1)) as load:
        pick(control, label=label)
    assert_private_lookup(load.value, case, query)


def pick_second_page_contact(control, contact, case):
    native = native_select(control)
    wrapper = native.locator("xpath=following-sibling::div[contains(@class, 'ts-wrapper')][1]")
    wrapper.get_by_role("combobox").click()
    menu = wrapper.locator(".ts-dropdown-content")
    name, query = "call-contacts", "Synthetic"
    with control.page.expect_response(lambda r: lookup_response(r, name, query, 1)) as first:
        wrapper.locator("input.dropdown-input").fill(query)
    assert_private_lookup(first.value, case, query)
    assert first.value.json()["more"]
    expect(
        menu.get_by_role("option", name="Synthetic Directory Desk 19", exact=False)
    ).to_be_visible()
    with control.page.expect_response(lambda r: lookup_response(r, name, query, 2)) as second:
        menu.evaluate("list => { list.scrollTop = list.scrollHeight; }")
    assert_private_lookup(second.value, case, query, page_number=2)
    menu.get_by_role("option", name=contact_label(contact), exact=True).click()


def test_flag_record_correct_void_and_retract(page: Page, demo, view: View):
    case = demo_cases([EXAMPLE])[EXAMPLE]
    author = User.objects.get(username="demo_pathologist")
    recorder = User.objects.get(username="demo_client_services")
    contact = add_contact(
        actor=recorder, client_id=case.client_id, name=LONG_NAME, email="call-desk@example.invalid"
    )
    ClientContact.objects.bulk_create(
        ClientContact(
            client_id=case.client_id,
            name=f"Synthetic Directory Desk {index:02}",
            email=f"directory-{index}@example.invalid",
        )
        for index in range(22)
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
    pick_private(field(dialog, "Told by"), "call-speakers", speaker_label(author), case)
    clinician = available_affiliations(recorder, case.pk).first()
    pick_private(
        field(dialog, "Clinician told"), "call-clinicians", clinician_label(clinician), case
    )
    dialog.get_by_role("button", name="Clear clinician told", exact=True).click()
    pick_second_page_contact(field(dialog, "Client contact told"), contact, case)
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


def test_leaving_the_call_log_and_restoring_a_page_clears_history_and_dialog(page: Page, demo):
    case = demo_cases([EXAMPLE])[EXAMPLE]
    operator = User.objects.get(username="demo_client_services")
    recipient = add_contact(
        actor=operator, client_id=case.client_id, name=LONG_NAME, email="forgotten@example.invalid"
    )
    entry = calls.record_call(**recording(operator, case, recipient, message=MESSAGE))
    address = reverse("reports:call_log", args=[case.pk])
    correction = reverse("reports:call_correct", args=[case.pk, entry.pk])
    erased = "Call log hidden after leaving the page."
    erased_action = "Call log action hidden after leaving the page."
    typed = "Synthetic wording typed before leaving."
    main = page.get_by_role("main")
    dialog = page.locator("#vr-form-dialog")
    sign_in(page, operator.username, demo.password)

    page.goto(address)
    expect(main).to_contain_text(MESSAGE)
    page.goto(reverse("cases:detail", args=[case.pk]))
    reads = AccessRecord.objects.filter(account=operator, object_id=str(case.pk)).count()
    page.go_back()
    if AccessRecord.objects.filter(account=operator, object_id=str(case.pk)).count() == reads:
        expect(main).to_contain_text(erased)
        assert MESSAGE not in page.content()
    else:
        expect(main).to_contain_text(MESSAGE)

    for event in ("pagehide", "pageshow"):
        page.goto(address)
        expect(main).to_contain_text(MESSAGE)
        page.get_by_role("link", name=re.compile("^Correct communication")).filter(
            has_text=f"entry {entry.sequence}"
        ).click()
        expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
        field(dialog, "What was communicated").fill(typed)
        page.evaluate(
            "kind => window.dispatchEvent(new PageTransitionEvent(kind, {persisted: true}))",
            event,
        )
        expect(main).to_contain_text(erased)
        expect(main.locator("a, button, form")).to_have_count(0)
        expect(dialog).to_contain_text(erased_action)
        expect(dialog.locator("form, input, textarea")).to_have_count(0)
        assert MESSAGE not in page.content() and typed not in page.content()
        assert typed not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
        dialog.get_by_role("button", name="Close form", exact=True).click()
        page.locator("#vr-form-discard").get_by_role("button", name="Discard changes").click()
        expect(dialog).to_be_hidden()

    operator.groups.clear()
    for url in (address, correction):
        response = page.goto(url)
        assert response.status == 403
        assert MESSAGE not in page.content() and typed not in page.content()
