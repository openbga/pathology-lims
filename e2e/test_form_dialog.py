"""Shared form dialogs keep page context, input, keyboard access and real POST semantics."""

import io
import re

import pytest
from conftest import NARROW
from django.urls import reverse
from helpers import field, sign_in
from PIL import Image
from playwright.sync_api import Locator, Page, expect
from test_archive import ARCHIVE_DIALOGS
from test_clinical_orders import CLINICAL_ORDER_DIALOGS
from test_clinical_tests import CLINICAL_TEST_DIALOGS
from test_consultation_returns import CONSULTATION_RETURN_DIALOGS
from test_correlation_pages import CORRELATION_DIALOGS
from test_cytology_pages import CYTOLOGY_DIALOGS
from test_external_systems import EXTERNAL_SYSTEM_DIALOGS
from test_further_work import FURTHER_WORK_DIALOGS
from test_gynecology_history import GYNECOLOGY_HISTORY_DIALOGS
from test_gynecology_setup import GYNECOLOGY_SETUP_DIALOGS
from test_gynecology_slides import GYNECOLOGY_SLIDE_DIALOGS
from test_intraoperative import INTRAOPERATIVE_DIALOGS
from test_marker_panel_orders import PANEL_ORDER_DIALOGS
from test_marker_results import MARKER_RESULT_DIALOGS
from test_outages import OUTAGE_DIALOGS
from test_outbound import OUTBOUND_DIALOGS
from test_portal_orders import PORTAL_ORDER_DIALOGS
from test_primary_screening import PRIMARY_SCREENING_DIALOGS
from test_reportable import REPORTABLE_DIALOGS
from test_rescreen_pages import RESCREEN_DIALOGS
from test_retention import RETENTION_DIALOGS
from test_workload_pages import WORKLOAD_DIALOGS

from core.form_surfaces import FORM_SURFACES

pytestmark = pytest.mark.django_db(transaction=True)


def open_client_form(page: Page, sign_in_as) -> tuple[Locator, Locator, str]:
    sign_in_as("client_services")
    page.goto(reverse("clients:client-list"))
    origin = page.url
    trigger = page.get_by_role("link", name="New organization", exact=True).first
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_focused()
    return dialog, trigger, origin


def no_document_overflow(page: Page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    ), "The dialog must not introduce horizontal document scrolling."


def test_first_edit_waits_for_slow_form_initialization_without_losing_input(page: Page, sign_in_as):
    """A delayed fragment must finish initializing before its first field accepts typing."""
    from clients.models import Client

    sign_in_as("client_services")
    page.goto(reverse("clients:client-list"))
    page.evaluate("htmx.config.defaultSettleDelay = 1000")
    page.get_by_role("link", name="New organization", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    code = field(dialog, "Account code")
    expect(code).to_be_disabled()
    # Start with a field other than the autofocus target. Late focus must not steal typing.
    code.fill("SLOW-1")
    expect(code).to_have_value("SLOW-1")
    expect(code).to_be_focused()
    field(dialog, "Organization name").fill("E2E slow dialog initialization")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    assert Client.objects.get(name="E2E slow dialog initialization").account_number == "SLOW-1"


def test_link_preserves_context_and_desktop_dialog_maximizes_restores_and_returns_focus(
    page: Page, sign_in_as
):
    dialog, trigger, origin = open_client_form(page, sign_in_as)
    expect(page).to_have_url(origin)
    frame = dialog.locator(".modal-content")
    normal = frame.bounding_box()
    viewport = page.viewport_size
    assert normal and viewport
    assert normal["x"] >= 23 and normal["y"] >= 23, normal
    assert normal["width"] <= viewport["width"] - 47, normal
    assert normal["height"] <= viewport["height"] - 47, normal
    no_document_overflow(page)

    maximize = dialog.locator("[data-vr-form-maximize]")
    maximize.click()
    expect(dialog.locator(".modal-dialog")).to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    full = frame.bounding_box()
    assert full
    assert full["x"] == pytest.approx(0, abs=1)
    assert full["y"] == pytest.approx(0, abs=1)
    assert full["width"] == pytest.approx(viewport["width"], abs=1)
    assert full["height"] == pytest.approx(viewport["height"], abs=1)
    maximize.click()
    expect(dialog.locator(".modal-dialog")).not_to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    restored = frame.bounding_box()
    assert restored
    assert restored["width"] == pytest.approx(normal["width"], abs=1)
    assert restored["x"] == pytest.approx(normal["x"], abs=1)

    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(origin)
    expect(trigger).to_be_focused()
    assert page.console_errors == []


def test_narrow_form_is_fullscreen_and_keeps_fields_and_actions_inside_viewport(
    page: Page, sign_in_as
):
    page.set_viewport_size(NARROW)
    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    frame = dialog.locator(".modal-content").bounding_box()
    assert frame
    assert frame["x"] == pytest.approx(0, abs=1)
    assert frame["y"] == pytest.approx(0, abs=1)
    assert frame["width"] == pytest.approx(NARROW["width"], abs=1)
    assert frame["height"] == pytest.approx(NARROW["height"], abs=1)
    no_document_overflow(page)
    field(dialog, "Internal notes").fill("Synthetic narrow-screen notes")
    save = dialog.get_by_role("button", name="Create organization", exact=True)
    save.scroll_into_view_if_needed()
    bounds = save.bounding_box()
    assert bounds and bounds["x"] >= 0
    assert bounds["x"] + bounds["width"] <= NARROW["width"] + 1
    assert bounds["y"] + bounds["height"] <= NARROW["height"] + 1
    expect(page).to_have_url(origin)
    assert page.console_errors == []


def test_dirty_dialog_keeps_edits_until_discard_is_explicit(page: Page, sign_in_as):
    from clients.models import Client

    dialog, trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E unsaved modal organization"
    field(dialog, "Organization name").fill(name)
    dialog.locator("[data-vr-form-close]").click()
    confirm = page.get_by_role("dialog", name="Discard unsaved changes?")
    keep = confirm.get_by_role("button", name="Keep editing", exact=True)
    expect(keep).to_be_focused()  # the safe choice takes the focus
    keep.click()
    expect(confirm).to_be_hidden()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(dialog).to_be_visible()

    editing = field(dialog, "Organization name")
    editing.press("Escape")
    expect(keep).to_be_focused()
    keep.press("Enter")
    expect(confirm).to_be_hidden()
    expect(editing).to_be_focused()
    expect(editing).to_have_value(name)

    page.keyboard.press("Escape")
    discard = confirm.get_by_role("button", name="Discard changes", exact=True)
    expect(discard).to_be_visible()
    discard.click()
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    trigger.click()
    expect(dialog).to_be_visible()
    expect(field(dialog, "Organization name")).to_have_value("")
    assert page.console_errors == []


def test_invalid_post_preserves_input_then_save_follows_server_redirect(page: Page, sign_in_as):
    from clients.models import Client

    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E validated modal organization"
    field(dialog, "Organization name").fill(name)
    field(dialog, "Account code").fill("MODAL-1")
    field(dialog, "General email").fill("invalid-email")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    email = field(dialog, "General email")
    expect(email).to_have_attribute("aria-invalid", "true")
    expect(email).to_be_focused()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(field(dialog, "Account code")).to_have_value("MODAL-1")
    expect(email).to_have_value("invalid-email")
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    email.fill("modal-organization@example.invalid")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(f"{name} added.", exact=True)).to_be_visible()
    client = Client.objects.get(name=name)
    expect(page).to_have_url(
        re.compile(re.escape(reverse("clients:client-detail", args=[client.pk])) + r"$")
    )
    assert client.email == "modal-organization@example.invalid"
    assert page.console_errors == []


def test_direct_form_url_opens_dialog_and_cancel_returns_to_its_list(page: Page, sign_in_as):
    sign_in_as("client_services")
    path = reverse("clients:client-create")
    page.goto(path)
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(page).to_have_url(re.compile(re.escape(reverse("clients:client-list")) + r"$"))
    expect(
        page.get_by_role("heading", name="Client organizations", exact=True, level=1)
    ).to_be_visible()
    expect(dialog).to_be_hidden()
    assert page.console_errors == []


def test_dialog_blocks_background_focus_and_traps_keyboard_in_both_directions(
    page: Page, sign_in_as
):
    dialog, trigger, _origin = open_client_form(page, sign_in_as)
    # Check inertness and actual focus without coupling to the shell wrapper IDs.
    assert trigger.evaluate("el => Boolean(el.closest('[inert]'))")
    trigger.evaluate("el => el.focus()")
    expect(trigger).not_to_be_focused()
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )

    controls = dialog.locator(
        'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), '
        'select:not([disabled]), textarea:not([disabled]), [tabindex="0"]'
    ).filter(visible=True)
    last = controls.last
    last.focus()
    page.keyboard.press("Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(last).not_to_be_focused()
    first = controls.first
    first.focus()
    page.keyboard.press("Shift+Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(first).not_to_be_focused()
    assert page.console_errors == []


def test_logo_upload_in_dialog_refuses_a_bad_file_and_keeps_the_dialog_open(page: Page, sign_in_as):
    from core.models import Lab

    sign_in_as("admin")
    page.goto(reverse("lab-profile"))
    origin = page.url
    seeded = Lab.objects.get().logo_id
    page.get_by_role("link", name="Replace logo", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    upload = dialog.locator("input[type=file]")
    upload.set_input_files({"name": "logo.png", "mimeType": "image/png", "buffer": b"not an image"})
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_contain_text("This file could not be read.")
    expect(dialog).to_be_visible()
    assert Lab.objects.get().logo_id == seeded

    buffer = io.BytesIO()
    Image.new("RGB", (300, 100), (20, 90, 140)).save(buffer, format="PNG")
    upload.set_input_files(
        {"name": "wide.png", "mimeType": "image/png", "buffer": buffer.getvalue()}
    )
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Logo saved.")).to_be_visible()
    expect(page).to_have_url(origin)
    assert Lab.objects.get().logo_id != seeded
    assert page.console_errors == []


def test_edit_dialog_from_the_record_page_reopens_on_error_and_saves_with_a_reason(
    page: Page, sign_in_as
):
    from clients.models import Client

    sign_in_as("client_services")
    client = Client.objects.get(name="Example Dermatology Associates")
    path = reverse("clients:client-detail", args=[client.pk])
    page.goto(path)
    trigger = page.get_by_role("link", name="Edit organization", exact=True)
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("Edit Example Dermatology Associates")
    field(dialog, "Main phone").fill("555-0199")
    # A change needs its reason; the refused save reopens the dialog with the same input.
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    reason = field(dialog, "Reason for change")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Main phone")).to_have_value("555-0199")
    client.refresh_from_db()
    assert client.phone != "555-0199"

    reason.fill("Synthetic phone change confirmed with the clinic.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_text("Changes recorded with their reason.", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    expect(page.get_by_role("main")).to_contain_text("555-0199")
    client.refresh_from_db()
    assert client.phone == "555-0199"
    assert page.console_errors == []


def _delivery_paths(admin, open_case):
    """Open-case copies, a signed delivery and a contact on a signed amendment."""
    from test_sign_out import PASSWORD, drafted_case, signer

    from clients.models import ClinicianAffiliation
    from reports.contacts import record_contact
    from reports.delivery import record_delivery
    from reports.models import AmendmentCategory, ReportDestination
    from reports.tests.amendments import amendment
    from reports.tests.conftest import sign
    from reports.tests.test_amendment_contacts import recording as contact_details
    from reports.tests.test_delivery import add, recording
    from requisitions.selectors import available_contacts

    link = ClinicianAffiliation.objects.get(clinician__family_name="Example-Moreno")
    recipient = add(admin, open_case, link, "fax")
    author = signer("e2e_dialog_author")
    drafted = drafted_case("E2E-DELIVERY-DIALOG", author)
    add(admin, drafted, link, "print")
    version = sign(author, drafted, password=PASSWORD)
    destination = ReportDestination.objects.get(version_id=version.pk)
    record_delivery(**recording(admin, version, destination))
    amended = amendment(
        author,
        drafted,
        version,
        category=AmendmentCategory.objects.get(code="DEMO-CARE-DETAIL"),
        password=PASSWORD,
    )
    person = available_contacts(admin, drafted.pk).first()
    contact = record_contact(**contact_details(admin, amended, person))
    return {
        "reports:contact_record": reverse("reports:contact_record", args=[amended.number]),
        "reports:contact_correct": reverse(
            "reports:contact_correct", args=[amended.number, contact.pk]
        ),
        "reports:contact_void": reverse("reports:contact_void", args=[amended.number, contact.pk]),
        "reports:copy_add": reverse("reports:copy_add", args=[open_case.pk]),
        "reports:copy_withdraw": reverse(
            "reports:copy_withdraw", args=[open_case.pk, recipient.pk]
        ),
        "reports:delivery_record": reverse(
            "reports:delivery_record", args=[version.number, destination.pk]
        ),
        "reports:delivery_void": reverse(
            "reports:delivery_void", args=[version.number, destination.pk]
        ),
    }


def _call_paths(admin, case):
    from reports import calls
    from reports.call_selectors import available_contacts
    from reports.tests.test_call_history import raising, recording

    contact = available_contacts(admin, case.pk).first()
    flag = calls.raise_finding(**raising(admin, case))
    entry = calls.record_call(**recording(admin, case, contact, flag=flag))
    return {
        "reports:finding_raise": reverse("reports:finding_raise", args=[case.pk]),
        "reports:finding_retract": reverse("reports:finding_retract", args=[case.pk, flag.pk]),
        "reports:call_record": reverse("reports:call_record", args=[case.pk]),
        "reports:call_correct": reverse("reports:call_correct", args=[case.pk, entry.pk]),
        "reports:call_void": reverse("reports:call_void", args=[case.pk, entry.pk]),
    }


def test_every_form_surface_opens_as_a_dialog_and_cancel_leaves_it(page: Page, sign_in_as, demo):
    from accounts.models import User
    from clients.models import Client, ClientContact
    from core.announcements import save_announcement
    from core.models import Announcement, LabCertificate
    from reports.models import AmendmentCategory, RemoteSite

    sign_in_as("admin")
    client = Client.objects.get(name="Example Dermatology Associates")
    contact = ClientContact.objects.filter(client=client).first()
    announcement, _changed = save_announcement(
        actor=User.objects.get(username="demo_admin"),
        instance=Announcement(title="E2E surface notice", body="Synthetic.", show_to_staff=True),
    )
    certificate = LabCertificate.objects.first()
    site = client.sites.first()
    portal_account = User.objects.get(username="demo_client")
    from django.contrib.auth.models import Group
    from django.utils import timezone

    from cases.days import laboratory_date
    from cases.models import Case
    from catalog.report_templates import Item, Kind, Section, create_template
    from catalog.selectors import offered_case_types, offered_marker_stains
    from catalog.services import create_marker_choice, create_marker_panel
    from custody.models import Location
    from custody.services import create_location
    from custody.tests.helpers import move
    from histology.microtomy import Cut, cut_slides
    from histology.models import Slide
    from processing.models import Run
    from referrals.directory import create_laboratory
    from referrals.dispatch import send
    from referrals.sources import upload as receive_original
    from referrals.sources import withdraw as withdraw_original
    from referrals.tests.test_dispatch import sending
    from referrals.tests.test_source_withdrawn import action as on_original
    from referrals.tests.test_sources import intake
    from signout.models import Diagnosis
    from signout.services import assign_case
    from snippets.models import Snippet, Target
    from stain_runs.lot_services import record_lot
    from stain_runs.selectors import to_repeat
    from stain_runs.tests import helpers as stain_run

    snippet = Snippet.objects.get(owner__isnull=True, target=Target.COMMENT, code="DEMO-NOTE")
    admin = User.objects.get(username="demo_admin")
    admin.groups.add(Group.objects.get(name="pathologist"))
    case_type = offered_case_types().exclude(kind="clinical").first()
    template = create_template(
        actor=admin,
        code="DIALOG",
        name="Demonstration — Dialog paper",
        case_types={case_type.pk: case_type.revision},
        sections=[Section("Appearance", [Item("Paper shape", Kind.TEXT, False)])],
    )
    marker_choice = create_marker_choice(actor=admin, code="DIALOG", name="Example dialog result")
    marker_panel = create_marker_panel(
        actor=admin,
        code="DIALOG",
        name="Example dialog panel",
        member_revision_ids=[offered_marker_stains().first().pk],
    )
    open_case = Case.objects.get(submitter_reference="DEMO-REQ-012", is_demonstration=True)
    open_part = open_case.parts.get(sequence=1)
    bench = Location.objects.get(code="DEMO-GROSS")
    outside = create_location(
        actor=admin, code="DIALOG-OUT", name="Example dialog outside", kind="external"
    )
    laboratory = create_laboratory(
        actor=admin,
        code="DIALOG-LAB",
        name="Example dialog laboratory",
        address="Example Harbour\nExample Region",
        location_revision_id=outside.revisions.get().pk,
    )
    create_location(
        actor=admin, code="DIALOG-OPEN", name="Example dialog spare place", kind="external"
    )
    # Correcting handling requires a prior placement on this open item.
    move(admin, open_case, open_part, bench)
    custody_item = [open_case.pk, "part", open_part.pk]
    # The demo leaves this processing run open and the cassette from this case unembedded.
    processing_run = Run.objects.get(processor="Demo processor B")
    cassette = open_part.blocks.get(number=1)
    # Ending a stain run requires a counted slide. Leave a separate run uncounted to abandon.
    repeat = Slide.objects.get(pk=to_repeat(admin).get()["pk"])
    next_number = repeat.block.slides.latest("number").number + 1
    (uncounted,) = cut_slides(
        actor=admin,
        case_id=repeat.part.case_id,
        kind="deeper",
        cuts=[Cut(repeat.block_id, next_number, 1)],
        stain=repeat.stain_revision.stain_id,
    )
    run_to_end = stain_run.start(admin, repeat)
    stain_run.scan(admin, run_to_end, repeat)
    run_lot = record_lot(
        actor=admin,
        run_id=run_to_end,
        name="Example dialog reagent",
        manufacturer="Example supplier",
        lot_number="DIALOG-LOT",
        expires_on=laboratory_date(timezone.now()),
    )
    lot_scope = [run_to_end, run_lot]
    run_to_abandon = stain_run.start(admin, uncounted)
    # The demonstration's drafted case, handed to the administrator: the draft editors open for the
    # case's pathologist only.
    drafted = Diagnosis.objects.get(case__submitter_reference="DEMO-REQ-003")
    assign_case(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=drafted.case_id,
        pathologist=admin,
        seen=drafted.case.assignments.get(replaced_by__isnull=True).pk,
        reason="Synthetic handover for the dialog check.",
    )
    from test_send_outs import new_material

    send_case, blocks = new_material("E2E-REFERRAL-DIALOG")
    send_out = send(**sending(admin, send_case, laboratory.revisions.get(), blocks[0]))
    dispatch_scope = [send_case.pk, send_out.pk]
    from emergency.tests.test_case_moves_and_cancellations import move as move_case

    source_case, source_blocks = new_material("E2E-ORIGINAL-DIALOG")
    original_send_out = send(
        **sending(admin, source_case, laboratory.revisions.get(), source_blocks[0])
    )
    original = receive_original(**intake(admin, original_send_out))
    from test_referral_originals import target_for_move

    move_case(admin, source_case.pk, target_for_move(admin))
    original_scope = [source_case.pk, original_send_out.pk, original.pk]
    stop_case, stop_blocks = new_material("E2E-STOP-DIALOG")
    unanswered = send(**sending(admin, stop_case, laboratory.revisions.get(), stop_blocks[0]))
    receive_original(**intake(admin, unanswered))
    withdraw_original(**on_original(admin, unanswered))
    paths = {
        **_delivery_paths(admin, open_case),
        **_call_paths(admin, drafted.case),
        "catalog:amendment-category-create": reverse("catalog:amendment-category-create"),
        "catalog:amendment-category-edit": reverse(
            "catalog:amendment-category-edit",
            args=[AmendmentCategory.objects.get(code="DEMO-DIAGNOSIS").pk],
        ),
        "catalog:remote-site-create": reverse("catalog:remote-site-create"),
        "catalog:remote-site-edit": reverse(
            "catalog:remote-site-edit", args=[RemoteSite.objects.get(code="DEMO-RS-01").pk]
        ),
        "reports:section_codes_edit": reverse("reports:section_codes_edit"),
        "catalog:marker-choice-create": reverse("catalog:marker-choice-create"),
        "catalog:marker-choice-edit": reverse(
            "catalog:marker-choice-edit", args=[marker_choice.pk]
        ),
        "catalog:report-template-create": reverse("catalog:report-template-create"),
        "catalog:report-template-edit": reverse("catalog:report-template-edit", args=[template.pk]),
        "catalog:report-template-retire": reverse(
            "catalog:report-template-retire", args=[template.pk]
        ),
        "catalog:marker-panel-create": reverse("catalog:marker-panel-create"),
        "catalog:marker-panel-edit": reverse("catalog:marker-panel-edit", args=[marker_panel.pk]),
        "clients:client-create": reverse("clients:client-create"),
        "clients:client-edit": reverse("clients:client-edit", args=[client.pk]),
        "clients:contact-create": reverse("clients:contact-create", args=[client.pk]),
        "clients:contact-edit": reverse("clients:contact-edit", args=[client.pk, contact.pk]),
        "clients:site-create": reverse("clients:site-create", args=[client.pk]),
        "clients:site-edit": reverse("clients:site-edit", args=[client.pk, site.pk]),
        "clients:portal-access-edit": reverse(
            "clients:portal-access-edit", args=[client.pk, portal_account.pk]
        ),
        "announcement-create": reverse("announcement-create"),
        "announcement-edit": reverse("announcement-edit", args=[announcement.pk]),
        "lab-profile-edit": reverse("lab-profile-edit"),
        "lab-fixative-limit-edit": reverse("lab-fixative-limit-edit"),
        "lab-oral-limit-edit": reverse("lab-oral-limit-edit"),
        "lab-case-delay-edit": reverse("lab-case-delay-edit"),
        "lab-intraoperative-limit-edit": reverse("lab-intraoperative-limit-edit"),
        "lab-portal-order-limit-edit": reverse("lab-portal-order-limit-edit"),
        "lab-unopened-report-limit-edit": reverse("lab-unopened-report-limit-edit"),
        "lab-send-out-report-limit-edit": reverse("lab-send-out-report-limit-edit"),
        "lab-call-log-edit": reverse("lab-call-log-edit"),
        "labels:layout-edit": reverse("labels:layout-edit", args=["container"]),
        "lab-logo-edit": reverse("lab-logo-edit"),
        "lab-certificate-create": reverse("lab-certificate-create"),
        "lab-certificate-edit": reverse("lab-certificate-edit", args=[certificate.pk]),
        "lab-contact-edit": reverse("lab-contact-edit", args=["privacy"]),
        "session-limits-edit": reverse("session-limits-edit", args=["portal"]),
        "second-factor-edit": reverse("second-factor-edit"),
        "reveal-confirmation-edit": reverse("reveal-confirmation-edit"),
        # A case nobody has: the administrator assigns it, and takes it while holding the
        # Pathologist role as well (given here: the demonstration's administrator does not).
        "signout:assign": reverse("signout:assign", args=[open_case.pk]),
        "signout:take": reverse("signout:take", args=[open_case.pk]),
        "emergency:settings": reverse("emergency:settings"),
        "signout:diagnosis-new": reverse("signout:diagnosis-new", args=[drafted.case_id]),
        "signout:diagnosis-edit": reverse(
            "signout:diagnosis-edit", args=[drafted.case_id, drafted.pk]
        ),
        # A case in work: the administrator does a supervisor's work (correct, cancel). Move to
        # another patient is a page of its own, with reveals in it (core.form_surfaces;
        # e2e/test_move_comparison.py).
        "cases:correct": reverse("cases:correct", args=[open_case.pk]),
        "cases:correct-part": reverse("cases:correct-part", args=[open_case.pk, open_part.pk]),
        "cases:cancel": reverse("cases:cancel", args=[open_case.pk]),
        "custody:handover": reverse("custody:handover", args=custody_item),
        "custody:correct": reverse("custody:correct", args=custody_item),
        "custody:location-create": reverse("custody:location-create"),
        "custody:location-edit": reverse("custody:location-edit", args=[bench.pk]),
        "referrals:laboratory-create": reverse("referrals:laboratory-create"),
        "referrals:laboratory-edit": reverse("referrals:laboratory-edit", args=[laboratory.pk]),
        "referrals:dispatch-create": reverse("referrals:dispatch-create", args=[send_case.pk]),
        "referrals:dispatch-correct": reverse("referrals:dispatch-correct", args=dispatch_scope),
        "referrals:dispatch-cancel": reverse("referrals:dispatch-cancel", args=dispatch_scope),
        "referrals:dispatch-void": reverse("referrals:dispatch-void", args=dispatch_scope),
        "referrals:dispatch-stop": reverse(
            "referrals:dispatch-stop", args=[stop_case.pk, unanswered.pk]
        ),
        "referrals:dispatch-return": reverse(
            "referrals:dispatch-return", args=[*dispatch_scope, send_out.lines.get().pk]
        ),
        "referrals:source-upload": reverse("referrals:source-upload", args=original_scope[:2]),
        "referrals:source-review": reverse("referrals:source-review", args=original_scope),
        "referrals:source-withdraw": reverse("referrals:source-withdraw", args=original_scope),
        "processing:start": reverse("processing:start"),
        "processing:end": reverse("processing:end", args=[processing_run.pk]),
        "processing:embed": reverse("processing:embed", args=[open_case.pk, cassette.pk]),
        "stain_runs:start": reverse("stain_runs:start"),
        "stain_runs:end": reverse("stain_runs:end", args=[run_to_end]),
        "stain_runs:abandon": reverse("stain_runs:abandon", args=[run_to_abandon]),
        "stain_runs:lot-record": reverse("stain_runs:lot-record", args=[run_to_end]),
        "stain_runs:lot-correct": reverse("stain_runs:lot-correct", args=lot_scope),
        "stain_runs:lot-remove": reverse("stain_runs:lot-remove", args=lot_scope),
        "snippets:create": reverse("snippets:create"),
        "snippets:edit": reverse("snippets:edit", args=[snippet.pk]),
        "snippets:retire": reverse("snippets:retire", args=[snippet.pk]),
    }
    # Starting emergency access is for an account that may use it: the demonstration's billing
    # account, on a demonstration case (after the administrator's loop below).
    from cases.models import Case

    start = reverse(
        "emergency:start",
        args=[Case.objects.filter(is_demonstration=True).order_by("pk").first().pk],
    )
    specialized = (
        FURTHER_WORK_DIALOGS
        | PANEL_ORDER_DIALOGS
        | MARKER_RESULT_DIALOGS
        | CYTOLOGY_DIALOGS
        | GYNECOLOGY_HISTORY_DIALOGS
        | GYNECOLOGY_SLIDE_DIALOGS
        | GYNECOLOGY_SETUP_DIALOGS
        | PRIMARY_SCREENING_DIALOGS
        | WORKLOAD_DIALOGS
        | RESCREEN_DIALOGS
        | CORRELATION_DIALOGS
        | CONSULTATION_RETURN_DIALOGS
        | INTRAOPERATIVE_DIALOGS
        | OUTAGE_DIALOGS
        | EXTERNAL_SYSTEM_DIALOGS
        | OUTBOUND_DIALOGS
        | PORTAL_ORDER_DIALOGS
        | REPORTABLE_DIALOGS
        | CLINICAL_TEST_DIALOGS
        | CLINICAL_ORDER_DIALOGS
        | ARCHIVE_DIALOGS
        | RETENTION_DIALOGS
    )
    assert set(paths) | {"emergency:start"} | specialized == set(FORM_SURFACES), (
        "A form route was added or removed: update this test."
    )
    dialog = page.locator("#vr-form-dialog")
    for name, path in paths.items():
        page.goto(path)
        expect(dialog, name).to_be_visible()
        expect(dialog.get_by_role("heading", level=1), name).to_have_count(1)
        expect(dialog.locator("#vr-form-content"), name).to_have_attribute("aria-busy", "false")
        expect(dialog.locator(":focus"), name).to_be_visible()
        control = dialog.locator(
            "form.vr-form :is(input, select, textarea, button):enabled:visible"
        )
        expect(control.first, name).to_be_visible()
        cancel = dialog.get_by_role("link", name="Cancel", exact=True)
        destination = cancel.evaluate("link => link.href")
        cancel.click()
        expect(dialog, name).to_be_hidden()
        expect(page, name).not_to_have_url(re.compile(re.escape(path) + r"$"))
        expect(page, name).to_have_url(destination)
        expect(page.locator("main#main"), name).to_be_visible()
    page.context.clear_cookies()
    sign_in(page, "demo_billing", demo.password)
    page.goto(start)
    expect(dialog, "emergency:start").to_be_visible()
    expect(dialog.get_by_role("heading", level=1), "emergency:start").to_have_count(1)
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog, "emergency:start").to_be_hidden()
    expect(page, "emergency:start").not_to_have_url(re.compile(re.escape(start) + r"$"))
    assert page.console_errors == []
