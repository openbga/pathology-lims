"""Follow the consultation demonstration through intake, release and quality review."""

from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_diagnosis import open_review, switch_to
from test_intraoperative import _dialog
from test_sign_out import sign_button

from accounts.models import User
from cases.seed import demo_cases
from core.lookups import staff_label
from intraoperative.models import Receipt
from reports.call_lookups import clinician_label, speaker_label
from reports.call_selectors import available_affiliations

pytestmark = pytest.mark.django_db(transaction=True)

RECEIVE = "Record consultation receipt"
RECORD = "Record preliminary result"
CORRELATE = "Record correlation"
COMMUNICATE = "Record communication"
ENTRIES = (
    ("Frozen section", "No", "Agreement"),
    ("Gross only", "No", "Minor discrepancy"),
    ("Touch preparation", "Yes", "Deferred"),
)


def _clock_value(instant):
    return instant.strftime("%Y-%m-%d %H:%M:%S")


def _submit(dialog, title):
    dialog.get_by_role("button", name=title, exact=True).press("Enter")
    # Saving may require both a committed write and navigation to the refreshed history.
    expect(dialog).to_be_hidden(timeout=15_000)


def test_seeded_consultations_from_receipt_to_signed_quality_counts(page, demo, settings):
    # Use an unambiguous laboratory clock even if the suite runs through a clock change.
    settings.TIME_ZONE = "UTC"
    reference = "DEMO-REQ-003"
    cases = demo_cases(["DEMO-REQ-002", reference])
    case = cases[reference]
    actor = User.objects.get(username="demo_pathologist")
    receiver = User.objects.get(username="demo_histotechnologist")
    recipient = available_affiliations(actor, case.pk).get(clinician=case.ordering_clinician)
    assert recipient.clinician.display_name == "Jordan Example-Moreno, PA-C"
    received = (case.received_at + timedelta(minutes=5)).replace(second=30, microsecond=0)
    history = reverse("intraoperative:history", args=[case.pk])
    log = reverse("reports:call_log", args=[case.pk])
    quality = reverse("quality-indicators")

    def consultation(number):
        return page.get_by_role("region", name=f"Consultation {number} · Part A", exact=True)

    def entry_action(number, title):
        link = consultation(number).get_by_role(
            "link", name=f"{title} for consultation {number}", exact=True
        )
        return _dialog(page, link, title)

    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("cases:detail", args=[cases["DEMO-REQ-002"].pk]))
    expect(page.get_by_text("Accessioned", exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name=RECEIVE, exact=True)).to_be_visible()
    page.goto(f"/cases/?q={reference}")
    page.get_by_role("link", name=case.number, exact=True).click()
    expect(page.get_by_text("Ready for review", exact=True).first).to_be_visible()
    for kind, _, _ in ENTRIES:
        receipt = _dialog(page, page.get_by_role("link", name=RECEIVE, exact=True), RECEIVE)
        pick(field(receipt, "Specimen part"), label="A")
        pick(field(receipt, "Consultation type"), label=kind)
        field(receipt, "Received at").fill(_clock_value(received))
        pick(field(receipt, "Received by"), label=staff_label(receiver))
        _submit(receipt, RECEIVE)
    receipts = Receipt.objects.filter(entry__case=case, received_by=receiver)
    assert receipts.filter(recorded_by__username="demo_client_services").count() == 3
    expect(consultation(1)).to_contain_text("Result pending")
    expect(consultation(1).get_by_role("link", name=RECORD)).to_have_count(0)

    switch_to(page, actor.username, demo.password)
    page.goto(history)
    missing = entry_action(1, RECORD)
    expect(missing).to_contain_text("No eligible communication")
    expect(missing.get_by_role("button", name=RECORD, exact=True)).to_have_count(0)
    missing.get_by_role("button", name="Close form", exact=True).click()

    for number, (_, deferred, outcome) in enumerate(ENTRIES, 1):
        page.goto(log)
        call = _dialog(page, page.get_by_role("link", name=COMMUNICATE, exact=True), COMMUNICATE)
        pick(field(call, "About"), label="Ordinary communication")
        pick(field(call, "Told by"), label=speaker_label(actor))
        pick(field(call, "Clinician told"), label=clinician_label(recipient))
        pick(field(call, "Method"), label="Phone")
        field(call, "Communication time").fill(_clock_value(received + timedelta(minutes=number)))
        field(call, "What was communicated").fill(f"Simulated phone exchange {number}.")
        pick(field(call, "Read back"), label="No" if number == 2 else "Yes")
        _submit(call, COMMUNICATE)
        communication = case.call_entries.get(sequence=number)

        page.goto(history)
        result = entry_action(number, RECORD)
        field(result, "Preliminary diagnosis").fill(f"Demonstration preliminary wording {number}.")
        pick(field(result, "Was the preliminary diagnosis deferred?"), label=deferred)
        pick(field(result, "Communication"), str(communication.pk))
        if number == 1:
            pick(field(result, "Blocks"), label="A1")
            pick(field(result, "Slides"), label="A1-2")
        _submit(result, RECORD)
        correlation = entry_action(number, CORRELATE)
        pick(field(correlation, "Correlation outcome"), label=outcome)
        _submit(correlation, CORRELATE)

    page.goto(log)
    correction = "Correct communication"
    exchange = page.locator(".vr-history-item").filter(has_text="Simulated phone exchange 2.")
    link = exchange.get_by_role("link", name=correction)
    change = _dialog(page, link, correction)
    field(change, "What was communicated").fill("Corrected simulated phone exchange.")
    field(change, "Reason").fill("Correct an error in the simulated exchange.")
    _submit(change, correction)
    replacement = case.call_entries.get(supersedes__sequence=2)

    open_review(page, case)
    expect(page.get_by_role("link", name="Sign out", exact=True)).to_have_count(0)
    expect(page.get_by_text("Not ready to sign out", exact=True)).to_be_visible()
    page.get_by_role("link", name="Intraoperative consultations", exact=True).click()
    expect(consultation(2)).to_contain_text("Result needs confirmation")
    expect(consultation(2)).to_contain_text("Superseded")
    correct = "Correct preliminary result"
    result = entry_action(2, correct)
    expect(native_select(field(result, "Communication"))).to_have_value("")
    pick(field(result, "Communication"), str(replacement.pk))
    field(result, "Reason").fill("Confirm the corrected simulated conversation.")
    _submit(result, correct)
    expect(consultation(2)).to_contain_text("Correlation needs review")
    renew = "Review correlation again"
    correlation = entry_action(2, renew)
    pick(field(correlation, "Correlation outcome"), label="Minor discrepancy")
    field(correlation, "Reason").fill("Compare again after the simulated conversation correction.")
    _submit(correlation, renew)

    month = received.strftime("%Y-%m")
    outcomes = page.get_by_role("table", name="Intraoperative correlation outcomes")

    def count(cohort):
        return outcomes.locator(f'a[href*="/{month}/intraoperative-outcomes/{cohort}/"]')

    switch_to(page, "demo_supervisor", demo.password)
    page.goto(quality)
    expect(page.get_by_role("table", name="Intraoperative reporting time")).to_have_count(0)
    expect(count("awaiting-correlation")).to_have_text("3")

    switch_to(page, actor.username, demo.password)
    open_review(page, case)
    page.get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click(timeout=30_000)  # Issuing includes generating the PDF.
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    signed = page.get_by_role("region", name="Intraoperative consultations", exact=True)
    expect(signed).to_contain_text("A1-2")
    expect(signed).not_to_contain_text("Corrected simulated phone exchange.")
    page.goto(history)
    expect(page.get_by_text("Consultation history is read-only.", exact=False)).to_be_visible()
    expect(page.get_by_role("link", name=RECEIVE, exact=True)).to_have_count(0)

    switch_to(page, "demo_supervisor", demo.password)
    page.goto(quality)
    for cohort in ("agreement", "minor", "deferred"):
        expect(count(cohort)).to_have_text("1")
    count("deferred").click()
    records = page.get_by_role("main").locator("tbody tr")
    expect(records).to_have_count(1)
    expect(records).to_contain_text("Consultation 3 · Part A")
    expect(records).not_to_contain_text("Demonstration preliminary wording")
    assert page.console_errors == []
