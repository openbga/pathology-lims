"""Gynecologic Screening keeps its links, editors and focus in both layouts and themes."""

import re

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from helpers import check_direct_form_dialog, field, grid_search, native_select, pick
from playwright.sync_api import expect
from test_phone_layout import PHONES, check, filter_button

from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import laboratory_date
from cases.models import Case
from catalog.models import Stain
from cytology.models import GynecologyScreen
from cytology.tests.primary_helpers import choices, ready_case

pytestmark = pytest.mark.django_db(transaction=True)

PRIMARY_SCREENING_DIALOGS = {"cytology:gynecology-action"}


def ready_example():
    seed = Case.objects.filter(is_demonstration=True, gynecology_workflow__isnull=False).first()
    part = seed.parts.get(designator="A")
    received = timezone.now()

    def accession_args(**changes):
        return {
            "client": seed.client_id,
            "patient": seed.patient_id,
            "priority": seed.priority_id,
            "collected_on": laboratory_date(received),
            "received_at": received,
            "received_via": "courier",
            "demonstration": True,
            "parts": [
                {
                    "site_text": "Example source",
                    "procedure": part.procedure_id,
                    "fixative": part.fixative_id,
                }
            ],
            **changes,
        }

    return ready_case(
        User.objects.get(username="demo_client_services"),
        accession_args,
        User.objects.get(username="demo_cytotechnologist"),
        User.objects.get(username="demo_histotechnologist"),
        Stain.objects.get(code="HE"),
        parts=1,
    )


def test_screening_keyboard_validation_and_no_script(page, sign_in_as, view, live_server):
    sign_in_as("cytotechnologist")
    case = ready_example()
    supervisor = User.objects.get(username="demo_supervisor")
    interpretation, adequacy = choices(
        supervisor, allow_release=False, is_negative=False, suffix="BROWSER1"
    )
    _, alternate = choices(supervisor, allow_release=False, is_negative=False, suffix="BROWSER2")
    detail = reverse("cytology:gynecology", args=[case.pk])
    queue = reverse("cytology:screening")
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    page.goto(reverse("dashboard"))
    pending = page.get_by_role("link", name=re.compile(r"^Gynecologic cases to screen"))
    expect(pending).to_have_attribute("href", f"{queue}?queue=gynecology")
    pending.press("Enter")
    row = page.get_by_role("rowheader", name=case.number)
    expect(row).to_contain_text("(demonstration)")
    if view.phone:
        check(page, "Gynecologic worklist", problems)
        filter_button(page).press("Enter")
        expect(page.get_by_role("dialog", name="Filter and sort")).to_be_visible()
    search = grid_search(page, "Filter the screening queue")
    search.fill(case.number)
    search.press("Enter")
    expect(page).to_have_url(re.compile(r"/screening/\?.*queue=gynecology"))
    expect(page.get_by_text(re.compile(r"Showing\s+1–1\s+of\s+1\s+case\b"))).to_be_visible()
    row.get_by_role("link").press("Enter")
    expect(page).to_have_url(re.compile(re.escape(detail) + "$"))
    expect(page.get_by_role("heading", name="Gynecologic screening", exact=True)).to_be_visible()

    check_direct_form_dialog(
        page,
        reverse("cytology:gynecology-action", args=[case.pk, "screen"]),
        title="Record screening",
        destination=detail,
    )
    start = page.get_by_role("link", name="Record screening", exact=True)
    start.press("Enter")
    dialog = page.get_by_role("dialog", name="Record screening")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    expect(dialog.locator(":focus")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(start).to_be_focused()

    start.press("Enter")
    expect(dialog).to_be_visible()
    interpretation_field = field(dialog, "Interpretation")
    adequacy_field = field(dialog, "Adequacy for part A")
    expect(native_select(interpretation_field)).to_have_value("")
    expect(native_select(adequacy_field)).to_have_value("")
    pick(interpretation_field, value=str(interpretation.pk))
    submit = dialog.get_by_role("button", name="Record screening", exact=True)
    submit.press("Enter")
    expect(dialog.get_by_text("This field is required.", exact=True)).to_be_visible()
    expect(adequacy_field).to_be_focused()
    expect(native_select(interpretation_field)).to_have_value(str(interpretation.pk))
    assert not GynecologyScreen.objects.filter(case=case).exists()
    if view.phone:
        page.set_viewport_size(PHONES[1])
        check(page, "Gynecologic form with validation", problems)
    pick(adequacy_field, value=str(adequacy.pk))
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Screening recorded.", exact=True)).to_be_visible()

    with page.context.browser.new_context(
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
        java_script_enabled=False,
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as context:
        fallback = context.new_page()
        fallback.goto(detail)
        fallback.get_by_role("link", name="Correct screening", exact=True).press("Enter")
        expect(fallback.get_by_role("heading", level=1)).to_have_text("Correct screening")
        control = field(fallback, "Adequacy for part A")
        expect(control).to_have_value(str(adequacy.pk))
        control.select_option(str(alternate.pk))
        field(fallback, "Reason").fill("Corrected the synthetic selection.")
        fallback.get_by_role("button", name="Correct screening", exact=True).press("Enter")
        expect(fallback.get_by_text("Screening corrected.", exact=True)).to_be_visible()
        expect(fallback.get_by_text(alternate.wording, exact=True)).to_be_visible()

    user = User.objects.get(username="demo_pathologist")
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="accounts",
            codename__in=[SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY],
        )
    )
    page.context.clear_cookies()
    sign_in_as("pathologist")
    page.goto(reverse("dashboard"))
    confirmation = page.get_by_role("link", name="Gynecologic cases to confirm")
    expect(confirmation).to_have_attribute("href", f"{queue}?queue=confirmation")
    expect(confirmation).to_contain_text("Oldest screened")
    confirmation.press("Enter")
    expect(page.locator("thead th").filter(has_text="Screened")).to_have_count(1)
    page.get_by_role("rowheader", name=case.number).get_by_role("link").press("Enter")
    page.get_by_role("link", name="Take this case", exact=True).press("Enter")
    taking = page.get_by_role("dialog", name=f"Take {case.number}")
    expect(taking).to_be_visible()
    expect(taking.get_by_role("heading", name=f"Take {case.number}")).to_be_focused()
    take = taking.get_by_role("button", name="Take this case", exact=True)
    expect(take).to_be_enabled()
    take.press("Enter")
    expect(taking).to_be_hidden()
    review_link = page.get_by_role("link", name="Gynecologic screening", exact=True)
    expect(review_link).to_have_attribute("href", detail)
    review_link.press("Enter")
    signing = page.get_by_role("link", name="Review gynecologic report", exact=True)
    expect(signing).to_have_attribute("href", reverse("reports:gynecology-sign", args=[case.pk]))
    signing.press("Enter")
    expect(
        page.get_by_role("heading", name="Review gynecologic report", exact=True)
    ).to_be_visible()
    assert not problems, problems
    assert not page.console_errors
