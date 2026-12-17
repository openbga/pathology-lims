"""Follow a new synthetic dispatch through review, cancellation and the return scan."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_in
from playwright.sync_api import expect
from test_assignment import accession
from test_marker_setup import check_help, check_layout, open_form

from accounts.models import User
from cases.days import laboratory_date
from custody.models import Location
from custody.services import create_location
from histology.services import gross_part
from referrals.directory import create_laboratory
from referrals.models import Dispatch, ReturnAttempt

pytestmark = pytest.mark.django_db(transaction=True)


def new_material(reference):
    case = accession(reference, ready=False)
    supervisor = User.objects.get(username="demo_supervisor")
    _, blocks = gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=case.parts.get().pk,
        description="Synthetic example material for the dispatch journey.",
        submission="entire",
        tissue_kept=False,
        blocks=["Synthetic example one", "Synthetic example two"],
    )
    return case, blocks


@pytest.fixture
def shipment(demo):
    case, _ = new_material("E2E-REFERRAL-DISPATCH")
    supervisor = User.objects.get(username="demo_supervisor")
    outside = create_location(
        actor=supervisor, code="E2E-SEND", name="Example Tamarack Quay", kind="external"
    )
    laboratory = create_laboratory(
        actor=supervisor,
        code="E2E-TAMARACK",
        name="Example Tamarack Laboratory",
        address="67 Synthetic Harbour\nExample Region",
        location_revision_id=outside.revisions.get().pk,
    ).revisions.get()
    place = Location.objects.get(code="DEMO-CABINET")
    return case, laboratory, place


def submit(dialog, label):
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    button = dialog.get_by_role("button", name=label, exact=True)
    if dialog.page.viewport_size["width"] < 576:
        assert button.bounding_box()["height"] >= 44
    button.press("Enter")


def choose_item(dialog, identifier):
    control = dialog.get_by_role("checkbox", name=re.compile(rf"^{re.escape(identifier)} · "))
    control.press("Space")
    expect(control).to_be_checked()


def test_supervisor_can_send_cancel_and_return_one_at_a_time(page, demo, view, shipment):
    case, laboratory, place = shipment
    first, second = f"{case.number}-A1", f"{case.number}-A2"
    sign_in(page, "demo_supervisor", demo.password)
    case_url = reverse("cases:detail", args=[case.pk])
    page.goto(case_url)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    panel = page.get_by_role("region", name="Send-outs")
    expect(panel.get_by_text("No send-outs recorded")).to_be_visible()

    dialog = open_form(page, "New send-out")
    expect(field(dialog, "Referral laboratory")).to_be_focused()
    check_help(page, dialog, "referrals-dispatch-create", "Review send-out")
    pick(field(dialog, "Referral laboratory"), label=f"{laboratory.code} · {laboratory.name}")
    field(dialog, "Test as written").fill("  Example study\n  Second line  ")
    field(dialog, "Date sent").fill(str(laboratory_date(timezone.now())))
    field(dialog, "Carrier").fill("Example transport")
    choose_item(dialog, first)
    choose_item(dialog, second)
    submit(dialog, "Review send-out")
    expect(field(dialog, "Tracking number")).to_be_focused()
    expect(field(dialog, "Test as written")).to_have_value("  Example study\n  Second line  ")
    field(dialog, "Tracking number").fill("000742")
    submit(dialog, "Review send-out")

    review = dialog.get_by_role("region", name="Review send-out")
    expect(review.get_by_text(laboratory.name, exact=True)).to_be_visible()
    expect(review.get_by_text("67 Synthetic Harbour", exact=False)).to_be_visible()
    roster = dialog.get_by_role("table", name="Material to send")
    expect(roster.get_by_role("rowheader", name=first)).to_be_visible()
    expect(roster.get_by_role("rowheader", name=second)).to_be_visible()
    assert not Dispatch.objects.filter(case=case).exists()
    submit(dialog, "Edit details")
    expect(field(dialog, "Tracking number")).to_have_value("000742")
    submit(dialog, "Review send-out")
    submit(dialog, "Record send-out")
    expect(dialog).to_be_hidden()
    entry = Dispatch.objects.get(case=case)
    expect(page.get_by_role("heading", name=f"{case.number}-SEND-1", level=1)).to_be_visible()
    expect(page.locator(".vr-page-meta")).to_contain_text("2 sent · 2 still out")
    check_help(page, page, "referrals-dispatch-detail", "Material sent")
    check_layout(page, view, "send-out record")

    dialog = open_form(page, "Cancel report request")
    expect(dialog.get_by_text("Outstanding items stay out", exact=False)).to_be_visible()
    field(dialog, "Reason").fill("Synthetic cancellation example.")
    submit(dialog, "Cancel report request")
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-page-meta")).to_contain_text("2 sent · 2 still out")
    expect(page.get_by_text("Material still out", exact=True)).to_be_visible()

    dialog = open_form(page, f"Record return for {first}")
    check_help(page, dialog, "referrals-dispatch-return", "Return to")
    pick(field(dialog, "Return to"), label=f"{place} · revision {place.revision}")
    identifier = field(dialog, "Item identifier")
    identifier.fill(first.lower())
    identifier.press("Enter")
    expect(dialog.get_by_text("Scan did not match", exact=True)).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    expect(identifier).to_be_focused()
    expect(identifier).to_have_value("")
    assert first.lower() not in dialog.inner_text()
    identifier.fill(first)
    identifier.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.locator(".vr-page-meta")).to_contain_text("2 sent · 1 still out")
    expect(page.get_by_role("region", name="Return attempts")).to_contain_text("Did not match")
    assert list(
        ReturnAttempt.objects.filter(line__dispatch=entry).values_list("outcome", flat=True)
    ) == ["mismatch", "matched"]
    page.goto(case_url)
    expect(panel).to_contain_text("2 sent · 1 still out")
    panel.get_by_role("rowheader", name=f"{case.number}-SEND-1").get_by_role("link").press("Enter")
    expect(page.get_by_role("link", name=f"Custody history for {second}")).to_be_visible()
    assert page.console_errors == []


def test_dispatch_and_return_with_scripts_disabled(browser, browser_context_args, demo, shipment):
    case, laboratory, place = shipment
    identifier = f"{case.number}-A1"
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        page = context.new_page()
        sign_in(page, "demo_supervisor", demo.password)
        page.goto(reverse("referrals:dispatch-create", args=[case.pk]))
        field(page, "Referral laboratory").select_option(str(laboratory.pk))
        field(page, "Test as written").fill("  Synthetic no-script\n Example  ")
        field(page, "Date sent").fill(str(laboratory_date(timezone.now())))
        field(page, "Carrier").fill("Example runner")
        field(page, "Tracking number").fill("0019")
        page.get_by_role("checkbox", name=re.compile(rf"^{re.escape(identifier)} · ")).check()
        page.get_by_role("button", name="Review send-out", exact=True).click()
        expect(page.get_by_role("table", name="Material to send")).to_be_visible()
        page.get_by_role("button", name="Record send-out", exact=True).click()
        expect(page.locator(".vr-page-meta")).to_contain_text("1 sent · 1 still out")
        entry = Dispatch.objects.get(case=case)
        assert entry.revisions.get().test == "  Synthetic no-script\n Example  "
        page.get_by_role("link", name=f"Record return for {identifier}").click()
        field(page, "Return to").select_option(str(place.revisions.get(revision=place.revision).pk))
        field(page, "Item identifier").fill(identifier)
        page.get_by_role("button", name="Record return", exact=True).click()
        expect(page.locator(".vr-page-meta")).to_contain_text("1 sent · 0 still out")
    finally:
        context.close()
