"""Workload dialogs, native editors and date navigation on desktop and phones."""

import re

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from helpers import check_direct_form_dialog, field
from playwright.sync_api import expect
from test_phone_layout import PHONES, check

from accounts.models import User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import laboratory_date
from cases.seed import DEMO_RELEASE, DEMO_RESCREEN_CHANGED, demo_cases
from cytology.models import WorkloadLimit, WorkloadPolicy

pytestmark = pytest.mark.django_db(transaction=True)

WORKLOAD_DIALOGS = {
    "cytology:workload-declaration",
    "cytology:workload-assessment",
    "cytology:workload-policy",
}
EXAMPLE_DATE = "2020-01-02"


def test_demo_rescreener_can_view_their_two_workload_slides(page, sign_in_as, view):
    sign_in_as("supervisor")
    page.goto(reverse("cytology:workload"))
    expect(page.get_by_role("heading", name="My workload", level=1)).to_be_visible()
    rolling = page.get_by_role("region", name="Slides in 24 hours")
    slides = rolling.get_by_role("rowheader")
    expect(slides).to_have_count(2)
    for case in demo_cases((DEMO_RELEASE, DEMO_RESCREEN_CHANGED)).values():
        expect(
            rolling.get_by_role("rowheader", name=f"{case.number} (demonstration)", exact=True)
        ).to_be_visible()
    expect(page.get_by_role("link", name="Correct hours", exact=True)).to_be_visible()
    if view.phone:
        problems = []
        for viewport in PHONES:
            page.set_viewport_size(viewport)
            check(page, "Demo rescreener workload", problems)
        assert not problems, "\n".join(problems)


def test_hours_keyboard_validation_and_native_date_navigation(page, sign_in_as, view, live_server):
    sign_in_as("cytotechnologist")
    workload = reverse("cytology:workload")
    day = reverse("cytology:workload", query={"day": EXAMPLE_DATE})
    if view.phone:
        page.set_viewport_size(PHONES[0])
    page.goto(day)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("heading", name="My workload", level=1)).to_be_visible()
    problems = []
    if view.phone:
        check(page, "My workload", problems)
    check_direct_form_dialog(
        page,
        reverse("cytology:workload-declaration", query={"day": EXAMPLE_DATE}),
        title="Record hours",
        destination=day,
    )
    start = page.get_by_role("link", name="Record hours", exact=True)
    start.press("Enter")
    dialog = page.get_by_role("dialog", name="Record hours")
    hours = field(dialog, "Screening hours")
    expect(hours).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(start).to_be_focused()
    start.press("Enter")
    expect(hours).to_be_focused()
    hours.fill("2.001")
    field(dialog, "Note").fill("Example browser note.")
    submit = dialog.get_by_role("button", name="Record hours")
    submit.press("Enter")
    expect(dialog.get_by_text(re.compile("no more than 2 decimal places")).first).to_be_visible()
    expect(hours).to_be_focused()
    expect(hours).to_have_value("2.001")
    expect(field(dialog, "Note")).to_have_value("Example browser note.")
    if view.phone:
        page.set_viewport_size(PHONES[1])
        check(page, "Workload validation", problems)
    hours.fill("2.50")
    submit.press("Enter")
    expect(page.get_by_text("Screening hours saved.", exact=True)).to_be_visible()
    expect(
        page.get_by_role("region", name="Screening hours").get_by_text(
            "Example browser note.", exact=True
        )
    ).to_be_visible()

    with page.context.browser.new_context(
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
        java_script_enabled=False,
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as context:
        fallback = context.new_page()
        fallback.goto(workload)
        fallback.locator('input[name="day"][type="date"]').fill(EXAMPLE_DATE)
        fallback.get_by_role("button", name="Show date").press("Enter")
        expect(fallback).to_have_url(re.compile(re.escape(day) + "$"))
        fallback.get_by_role("link", name="Correct hours").press("Enter")
        expect(fallback.get_by_role("heading", level=1)).to_have_text("Correct hours")
        expect(field(fallback, "Screening hours")).to_have_value("2.50")
        field(fallback, "Screening hours").fill("2.75")
        field(fallback, "Reason").fill("Corrected the example total.")
        fallback.get_by_role("button", name="Correct hours").press("Enter")
        expect(fallback.get_by_text("Screening hours saved.", exact=True)).to_be_visible()
        expect(
            fallback.get_by_text("Corrected the example total.", exact=True).first
        ).to_be_visible()
    assert not problems, "\n".join(problems)


def test_supervision_and_admin_editors_without_javascript(page, sign_in_as, view, live_server):
    admin = User.objects.get(username="demo_admin")
    admin.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename=SUPERVISE_CYTOLOGY_CAPABILITY
        )
    )
    screen_user = User.objects.get(username="demo_cytotechnologist")
    sign_in_as("admin")
    limits = reverse("cytology:workload-limits")
    existing_policy = WorkloadPolicy.objects.get(sequence=1)
    existing_limit = WorkloadLimit.objects.get(user=screen_user, sequence=1)
    maximum = existing_policy.maximum + 1
    policy = reverse("cytology:workload-policy")
    check_direct_form_dialog(
        page,
        policy,
        title="Workload policy",
        destination=reverse("lab-profile"),
        primary="Save policy",
    )
    check_direct_form_dialog(
        page,
        reverse("cytology:workload-assessment", args=[screen_user.pk]),
        title="Update assessment",
        destination=limits,
        primary="Update assessment",
    )
    with page.context.browser.new_context(
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
        java_script_enabled=False,
        viewport=view.viewport,
        color_scheme=view.theme,
    ) as context:
        fallback = context.new_page()
        fallback.goto(policy)
        expect(fallback.get_by_role("heading", level=1)).to_have_text("Workload policy")
        expect(fallback.get_by_text("Demonstration", exact=True)).to_be_visible()
        expect(field(fallback, "Laboratory maximum")).to_have_value(str(existing_policy.maximum))
        expect(field(fallback, "Reassessment period")).to_have_value(
            str(existing_policy.review_months)
        )
        field(fallback, "Laboratory maximum").fill(str(maximum))
        field(fallback, "Reassessment period").fill("7")
        field(fallback, "Reason").fill("Updated the example maximum.")
        fallback.get_by_role("button", name="Save policy").press("Enter")
        expect(
            fallback.get_by_text("Laboratory workload policy saved.", exact=True)
        ).to_be_visible()

        fallback.goto(limits)
        row = fallback.get_by_role("row").filter(has_text=screen_user.get_full_name())
        row.get_by_role("link", name=re.compile("Update assessment")).press("Enter")
        expect(fallback.get_by_role("heading", level=1)).to_have_text("Update assessment")
        expect(fallback.get_by_text("Demonstration", exact=True)).to_be_visible()
        expect(field(fallback, "Personal limit")).to_have_value(str(existing_limit.limit))
        field(fallback, "Personal limit").fill(str(maximum))
        fallback.locator('input[name="assessed_on"][type="date"]').fill(
            laboratory_date(timezone.now()).isoformat()
        )
        field(fallback, "Reason").fill("Updated the example assessment.")
        fallback.get_by_role("button", name="Update assessment").press("Enter")
        expect(fallback.get_by_text("Workload assessment saved.", exact=True)).to_be_visible()
    page.goto(limits)
    expect(page.get_by_role("heading", name="Workload limits", level=1)).to_be_visible()
    if view.phone:
        for viewport in PHONES:
            page.set_viewport_size(viewport)
            problems = []
            check(page, "Workload limits", problems)
            assert not problems, "\n".join(problems)
