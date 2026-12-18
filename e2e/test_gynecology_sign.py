"""Review and issue either gynecologic original route from synthetic case work."""

import re

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import expect
from test_report_addenda import check_layout

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY
from cases.days import laboratory_date
from cases.models import Case
from cases.seed import demo_cases
from cases.services import accession_case
from catalog.gynecology import authority_for
from catalog.selectors import default_stain
from core.models import AccessRecord
from cytology.gynecology import record_history
from cytology.tests.primary_helpers import choices, grant, revise, screen
from cytology.tests.rescreen_helpers import draw, rescreen
from cytology.tests.screen_helpers import direct
from cytology.tests.test_gynecology_history import form as history_form
from histology.tests.test_staining_services import done
from reports.models import GynecologyRelease, ReportVersion
from reports.tests.gynecology_helpers import supervise
from reports.tests.test_gynecology_release import assign

pytestmark = pytest.mark.django_db(transaction=True)

PRIVATE_HISTORY = "Synthetic dated history supplied by the example office."


def ready_case(route):
    example = demo_cases(["DEMO-REQ-006"])["DEMO-REQ-006"]
    source = example.parts.get(designator="A")
    supervisor = User.objects.get(username="demo_supervisor")
    accessioner = User.objects.get(username="demo_client_services")
    screener = User.objects.get(username="demo_cytotechnologist")
    received = timezone.now()
    receipt = accession_case(
        actor=accessioner,
        client=example.client_id,
        patient=example.patient_id,
        case_type=example.case_type_id,
        priority=example.priority_id,
        collected_on=laboratory_date(received),
        received_at=received,
        received_via="courier",
        demonstration=True,
        parts=[
            {
                "site_text": "Example source",
                "procedure": source.procedure_id,
                "fixative": source.fixative_id,
            }
        ],
    )
    case = Case.objects.get(pk=receipt.pk)
    part = case.parts.get()
    history = history_form(accessioner, case)
    assert history["preparations"] == {part.pk: "smear"}
    record_history(**history, treatment=PRIVATE_HISTORY)
    slide = direct(screener, part, default_stain(), "smear")
    done(User.objects.get(username="demo_histotechnologist"), case, slide)
    interpretation, adequacy = choices(supervisor, allow_release=route == "direct", suffix="E2E")
    screen(screener, case, interpretation, adequacy)
    draw(supervisor, case)
    rescreen(supervisor, case, interpretation)
    if route == "confirmation":
        actor = supervise(User.objects.get(username="demo_pathologist"))
        assign(case, supervisor, actor)
    else:
        actor = screener
        authority = authority_for(actor.pk)
        if authority is None or not authority.granted:
            grant(supervisor, actor)
    actor.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    return case, interpretation, supervisor


def review_link(page, case):
    url = reverse("reports:gynecology-sign", args=[case.pk])
    return page.get_by_role("main").locator(f'a[href="{url}"]')


@pytest.mark.parametrize(
    ("route", "role", "command", "signed_label"),
    [
        ("direct", "cytotechnologist", "Sign and release", "Released by"),
        ("confirmation", "pathologist", "Confirm and sign", "Confirmed by"),
    ],
)
def test_review_and_sign_with_keyboard(
    page, sign_in_as, demo, view, route, role, command, signed_label
):
    case, interpretation, supervisor = ready_case(route)
    screening = reverse("cytology:gynecology", args=[case.pk])
    sign_in_as(role)
    page.goto(screening)
    review_link(page, case).press("Enter")
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", level=1)).to_have_text("Review gynecologic report")
    shown = main.get_by_role("region", name="Gynecologic screening")
    expect(shown).to_contain_text(interpretation.wording)
    expect(main).not_to_contain_text(PRIVATE_HISTORY)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(main.locator("[data-vr-kept]")).to_have_count(0)
    cancel = main.get_by_role("link", name="Cancel", exact=True)
    cancel.press("Enter")
    expect(page).to_have_url(re.compile(f"{re.escape(screening)}$"))
    review_link(page, case).press("Enter")

    password = field(page, "Your password")
    submit = main.get_by_role("button", name=command, exact=True)
    check_layout(page, view, f"{route} report review", primary=submit)
    submit.press("Enter")
    expect(password).to_be_focused()
    expect(password).to_have_attribute("aria-invalid", "true")
    expect(password).to_have_value("")
    assert not ReportVersion.objects.filter(report__case=case).exists()

    latest = revise(supervisor, interpretation, position=interpretation.position + 1)
    password.fill(demo.password)
    submit.press("Enter")
    expect(main.get_by_text("Read it again before signing.", exact=False)).to_be_visible()
    expect(password).to_have_value("")
    assert not ReportVersion.objects.filter(report__case=case).exists()
    assert latest.wording == interpretation.wording

    password.fill(demo.password)
    password.press("Tab")
    expect(cancel).to_be_focused()
    page.keyboard.press("Tab")
    expect(submit).to_be_focused()
    page.keyboard.press("Enter")
    number = f"{case.number}-R1"
    expect(main.get_by_role("heading", level=1, name=number)).to_be_visible()
    expect(shown).to_contain_text(signed_label)
    expect(shown).to_contain_text(interpretation.wording)
    expect(main).not_to_contain_text(PRIVATE_HISTORY)
    check_layout(page, view, "Signed gynecologic original")
    release = GynecologyRelease.objects.get(case_id=case.pk)
    assert release.route == route
    assert release.result.interpretation.choice_id == interpretation.choice_id
    reads = AccessRecord.objects.filter(
        object_type="cases.case", object_id=str(case.pk), kind="record"
    )
    assert reads.exists()
    assert reads.filter(patient_at_read_id=case.patient_id).count() == reads.count()
    assert page.console_errors == []


def test_masked_review_and_validation_without_javascript(
    page, browser, live_server, sign_in_as, demo
):
    case, interpretation, _supervisor = ready_case("direct")
    sign_in_as("cytotechnologist")
    context = browser.new_context(
        java_script_enabled=False,
        base_url=live_server.url,
        storage_state=page.context.storage_state(),
    )
    try:
        native = context.new_page()
        native.goto(reverse("cytology:gynecology", args=[case.pk]))
        review_link(native, case).press("Enter")
        main = native.get_by_role("main")
        expect(main).to_contain_text(interpretation.wording)
        expect(main).not_to_contain_text(PRIVATE_HISTORY)
        submit = main.get_by_role("button", name="Sign and release")
        submit.press("Enter")
        password = field(native, "Your password")
        expect(password).to_have_attribute("aria-invalid", "true")
        expect(password).to_be_focused()
        password.fill(demo.password)
        submit.press("Enter")
        expect(main.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    finally:
        context.close()
