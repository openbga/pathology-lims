"""Correct synthetic signed findings with the keyboard, including a changed choice."""

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, native_select, pick
from playwright.sync_api import expect
from test_report_addenda import check_layout
from test_sign_out import header

from accounts.models import User
from cases.days import laboratory_date
from cases.models import Case
from catalog.selectors import default_stain
from cytology.tests.primary_helpers import choices, revise, screen
from cytology.tests.rescreen_helpers import draw, rescreen
from cytology.tests.screen_helpers import direct
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done
from reports.models import ReportVersion
from reports.tests.gynecology_helpers import issue, supervise
from signout.services import assign_case

pytestmark = pytest.mark.django_db(transaction=True)


def original(supervisor, password):
    # A separate case leaves the demonstration queues and screenings as seeded.
    example = Case.objects.filter(is_demonstration=True, gynecology_workflow__isnull=False).first()
    source = example.parts.get(designator="A")
    received = timezone.now()
    case = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=example.client_id,
        patient=example.patient_id,
        case_type=example.case_type_id,
        priority=example.priority_id,
        collected_on=laboratory_date(received),
        received_at=received,
        received_via="courier",
        demonstration=True,
        parts=[
            dict(
                site_text="Synthetic source",
                procedure=source.procedure_id,
                fixative=source.fixative_id,
            )
        ],
        gynecology={"preparations": ("liquid_based",)},
    )
    screener = User.objects.get(username="demo_cytotechnologist")
    slide = direct(screener, case.parts.get(), default_stain(), "liquid_based")
    done(User.objects.get(username="demo_histotechnologist"), case, slide)
    screen(screener, case, *choices(supervisor, allow_release=False, suffix="FIRST"))
    draw(supervisor, case)
    rescreen(supervisor, case)
    signer = supervise(User.objects.get(username="demo_pathologist"))
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    return issue(signer, case, password=password)


def test_amend_findings_after_a_catalog_change(page, demo, sign_in_as, view):
    supervisor = User.objects.get(username="demo_supervisor")
    first = original(supervisor, demo.password)
    interpretation, adequacy = choices(supervisor, suffix="NEXT")
    sign_in_as("pathologist")
    page.goto(reverse("reports:amend", args=[first.number]))
    actions = header(page)
    main = page.get_by_role("main")
    save = actions.get_by_role("button", name="Save changes")
    review = actions.get_by_role("button", name="Review amendment")
    sign = actions.get_by_role("button", name="Sign amendment")
    reason = field(page, "Reason")
    result = field(page, "Interpretation")
    assessment = field(page, "Adequacy (A)")
    pick(
        field(page, "Category"),
        label="Other information relevant to care corrected (DEMO-CARE-DETAIL)",
    )
    reason.fill("Correct the demonstration findings.")
    actions.get_by_role("button", name="Open amendment").press("Enter")
    expect(main.get_by_role("group", name="Gynecologic findings")).to_be_visible()
    expect(main.get_by_text("Diagnoses and comments")).to_have_count(0)
    check_layout(page, view, "Gynecologic amendment", primary=save)
    pick(result, str(interpretation.pk))
    pick(assessment, str(adequacy.pk))
    reason.clear()
    save.press("Enter")
    expect(reason).to_be_focused()
    expect(native_select(result)).to_have_value(str(interpretation.pk))
    expect(native_select(assessment)).to_have_value(str(adequacy.pk))
    reason.fill("Correct the demonstration findings.")
    save.press("Enter")
    review.press("Enter")
    selected = main.get_by_role("region", name="Review amendment")
    expect(selected).to_contain_text(interpretation.wording)
    expect(selected).to_contain_text(adequacy.wording)
    check_layout(page, view, "Review gynecologic amendment", primary=sign)
    revised = revise(supervisor, interpretation, wording="Revised example wording.")
    field(page, "Your password").fill(demo.password)
    sign.press("Enter")
    expect(main).to_contain_text("Gynecologic choices changed")
    expect(native_select(assessment)).to_have_value(str(adequacy.pk))
    expect(review).to_have_count(0)
    save.press("Enter")
    expect(result).to_be_focused()
    expect(main).to_contain_text("Choose a current result or select Leave unchanged.")
    result.press("ArrowDown")
    option = page.get_by_role("option").filter(has_text=revised.wording)
    expect(option).to_be_visible()
    for _ in range(page.get_by_role("option").count()):
        if option.evaluate("el => el.classList.contains('active')"):
            break
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(native_select(result)).to_have_value(str(revised.pk))
    save.press("Enter")
    review.press("Enter")
    expect(selected).to_contain_text(revised.wording)
    expect(selected).not_to_contain_text(interpretation.wording)
    field(page, "Your password").fill(demo.password)
    sign.press("Enter")
    report = main.get_by_role("region", name="Gynecologic screening")
    expect(report).to_contain_text(first.number)
    expect(report).to_contain_text(revised.wording)
    expect(report).to_contain_text(adequacy.wording)
    expect(report.get_by_text("Corrected in", exact=True)).to_have_count(2)
    assert ReportVersion.objects.get(replaces_id=first.pk).number == f"{first.case_number}-R2"
    assert not page.console_errors
