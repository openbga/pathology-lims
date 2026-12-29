"""Order a clinical test on a specimen of a demonstration clinical case, cancel an order, record
and correct a result, record a limit and a result that cannot be given, review one, return one and
answer it, sign the report of the reviewed results, and correct a signed result in an amendment:
with the keyboard, at desktop and phone widths in both themes. A result is also flagged for a call
and the call recorded. Synthetic data only."""

import re
from decimal import Decimal

import pytest
from accessibility import violations
from conftest import View
from helpers import check_direct_form_dialog, field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_external_systems import dialog_of
from test_phone_layout import check, check_list_layout

from accounts.models import User
from cases.seed import demo_cases
from clinical import results, reviews
from clinical.models import ClinicalOrder
from reports.call_lookups import clinician_label, speaker_label
from reports.call_models import CallEntry
from reports.call_selectors import available_affiliations
from reports.models import AmendmentCategory

pytestmark = pytest.mark.django_db(transaction=True)

CASE = "DEMO-REQ-CLIN-01"
READY = "DEMO-REQ-CLIN-02"
CLINICAL_ORDER_DIALOGS = {
    "clinical:order",
    "clinical:cancel",
    "clinical:result",
    "clinical:review",
    "clinical:return",
    "clinical:confirm",
    "reports:finding_flag_result",
}


def looker(page, view, problems):
    def look(where):
        assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
        problems.extend(f"{where}: {problem}" for problem in violations(page))
        if view.phone:
            check(page, where, problems)

    return look


def test_a_test_is_ordered_and_an_order_cancelled(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_client_services", demo.password)
    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    serum = panel.get_by_role("table", name="Specimen A · Serum", exact=True)
    expect(serum.get_by_role("row")).to_have_count(2)
    urine = panel.get_by_role("table", name="Specimen C · Urine", exact=True)
    expect(urine.get_by_role("row", name=re.compile("URCX"))).to_contain_text("Cancelled")
    # Every table fits its card, and a cancelled order's status stays on one line.
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    status = urine.get_by_role("row", name=re.compile("URCX")).locator(".vr-status")
    assert status.bounding_box()["height"] < 40
    look("case")

    opener = panel.get_by_role("link", name="Order tests on specimen A", exact=True)
    opener.press("Enter")
    dialog = dialog_of(page, "Order tests on specimen A")
    dialog.get_by_role("button", name="Order tests", exact=True).press("Enter")
    expect(dialog.get_by_text("Choose at least one test.").first).to_be_visible()
    look("order")
    pick(field(dialog, "Tests"), label=["Rubella IgG (RUB-G), Serology"])
    dialog.get_by_role("button", name="Order tests", exact=True).press("Enter")
    expect(page.get_by_text("Test ordered.", exact=True)).to_be_visible()
    rubella = serum.get_by_role("row", name=re.compile("RUB-G"))
    expect(rubella).to_contain_text("Ordered")

    rubella.get_by_role("link", name=re.compile("^Cancel")).press("Enter")
    dialog = dialog_of(page, "Cancel test order")
    expect(dialog).to_contain_text("Rubella IgG")
    look("cancel")
    field(dialog, "Reason for cancelling").fill("Ordered on the wrong specimen.")
    dialog.get_by_role("button", name="Cancel order", exact=True).press("Enter")
    expect(
        page.get_by_text("Order cancelled. It stays on the case with its reason.")
    ).to_be_visible()
    expect(rubella).to_contain_text("Ordered on the wrong specimen.")
    expect(rubella.get_by_role("link")).to_have_count(0)
    look("case after")
    assert not problems, "\n".join(problems)


def test_a_result_is_recorded_from_the_list_and_corrected_on_the_case(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/clinical/to-perform/")
    waiting = page.get_by_role("row", name=re.compile("GLU"))
    expect(waiting).to_contain_text(f"{case.number}-A")
    look("list")
    waiting.get_by_role("link", name=re.compile("^Record result")).press("Enter")
    dialog = dialog_of(page, "Record result of Glucose")
    record = dialog.get_by_role("button", name="Record result", exact=True)
    record.press("Enter")
    expect(dialog.get_by_text("Enter a number.").first).to_be_visible()
    look("refused")
    number = dialog.get_by_role("textbox").first
    number.fill("5.4")
    record.press("Enter")
    expect(page.get_by_text("Result recorded.", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile("/clinical/to-perform/$"))
    expect(waiting).to_have_count(0)

    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    glucose = panel.get_by_role("row", name=re.compile("GLU"))
    expect(glucose).to_contain_text("Result recorded")
    glucose.get_by_role("link", name=re.compile("^Correct result")).press("Enter")
    dialog = dialog_of(page, "Correct result of Glucose")
    expect(dialog.get_by_role("textbox").first).to_have_value("5.4")
    dialog.get_by_role("textbox").first.fill("4.5")
    field(dialog, "Reason for correction").fill("Two digits were swapped.")
    look("correction")
    dialog.get_by_role("button", name="Save correction", exact=True).press("Enter")
    expect(page.get_by_text("Result corrected.", exact=True)).to_be_visible()
    expect(glucose).to_contain_text("Two digits were swapped.")
    expect(glucose.get_by_text("5.4", exact=True)).to_be_hidden()
    glucose.locator("summary").press("Enter")
    expect(glucose.get_by_text("5.4", exact=True)).to_be_visible()
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("case")
    assert not problems, "\n".join(problems)


def test_a_limit_and_a_result_that_cannot_be_given(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    clotting = panel.get_by_role("row", name=re.compile("Prothrombin"))
    expect(clotting).to_contain_text("More than 120.0 s")
    expect(clotting).to_contain_text("Cannot be given")
    glucose = panel.get_by_role("row", name=re.compile("GLU"))
    glucose.get_by_role("link", name=re.compile("^Record result")).press("Enter")
    dialog = dialog_of(page, "Record result of Glucose")
    dialog.get_by_role("textbox").first.fill("<1.1")
    look("limit")
    dialog.get_by_role("button", name="Record result", exact=True).press("Enter")
    expect(glucose).to_contain_text("Less than 1.1 mmol/L")

    glucose.get_by_role("link", name=re.compile("^Correct result")).press("Enter")
    dialog = dialog_of(page, "Correct result of Glucose")
    expect(dialog.get_by_role("textbox").first).to_have_value("<1.1")
    pick(field(dialog, "Results that cannot be given"), label=["Glucose"])
    field(dialog, "Why they cannot be given").fill("The serum was hemolyzed.")
    field(dialog, "Reason for correction").fill("The specimen was unsuitable.")
    save = dialog.get_by_role("button", name="Save correction", exact=True)
    save.press("Enter")
    expect(
        dialog.get_by_text(re.compile("^Leave this empty, or take it out")).first
    ).to_be_visible()
    look("refused")
    dialog.get_by_role("textbox").first.fill("")
    save.press("Enter")
    expect(page.get_by_text("Result corrected.", exact=True)).to_be_visible()
    expect(glucose).to_contain_text("The serum was hemolyzed.")
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("case")
    assert not problems, "\n".join(problems)


def test_a_corrected_result_is_reviewed_from_the_list(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/clinical/to-review/")
    waiting = page.get_by_role("row", name=re.compile("CBC"))
    expect(waiting).to_contain_text(f"{case.number}-B")
    expect(waiting).to_contain_text("Correction")
    look("list")
    waiting.get_by_role("link", name=re.compile("^Review result")).press("Enter")
    dialog = dialog_of(page, "Review result of Complete blood count")
    expect(dialog.get_by_text("252", exact=True)).to_be_visible()
    expect(dialog.get_by_text("25", exact=True)).to_be_hidden()
    dialog.locator("summary").press("Enter")
    expect(dialog.get_by_text("25", exact=True)).to_be_visible()
    look("review")
    dialog.get_by_role("button", name="Mark reviewed", exact=True).press("Enter")
    expect(page.get_by_text("Result marked reviewed.", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile("/clinical/to-review/$"))
    expect(page.get_by_text("No results to review")).to_be_visible()
    look("empty list")

    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    count = panel.get_by_role("row", name=re.compile("CBC"))
    expect(count).to_contain_text("Result reviewed")
    expect(count.get_by_role("link", name=re.compile("^Review result"))).to_have_count(0)
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("case")
    assert not problems, "\n".join(problems)


def test_a_result_is_returned_confirmed_and_returned_again_then_corrected(
    page: Page, demo, view: View
):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/clinical/to-review/")
    count = page.get_by_role("row", name=re.compile("CBC"))
    count.get_by_role("link", name=re.compile("^Review result")).press("Enter")
    dialog = dialog_of(page, "Review result of Complete blood count")
    look("review")
    dialog.get_by_role("link", name="Return result", exact=True).press("Enter")
    dialog = dialog_of(page, "Return result of Complete blood count")
    send = dialog.get_by_role("button", name="Return result", exact=True)
    send.press("Enter")
    expect(field(dialog, "Reason for returning")).to_have_attribute("aria-invalid", "true")
    look("return refused")
    field(dialog, "Reason for returning").fill("The platelet count does not match the smear.")
    send.press("Enter")
    expect(page.get_by_text(re.compile("^Result returned. It waits in"))).to_be_visible()
    expect(page).to_have_url(re.compile("/clinical/to-review/$"))
    expect(page.get_by_text("No results to review")).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/clinical/to-perform/?returned=yes")
    # The demonstration's own returned result waits beside this one.
    expect(page.get_by_role("row", name=re.compile("RUB-G"))).to_contain_text("Returned")
    expect(count).to_contain_text("Returned")
    look("returned results")
    if view.phone:
        page.goto("/clinical/to-perform/")  # the check starts from a list without filters
        check_list_layout(page, "tests and returned results", view.viewport, problems)
        page.goto("/clinical/to-perform/?returned=yes")
    count.get_by_role("link", name=re.compile("^Answer return")).press("Enter")
    dialog = dialog_of(page, "Correct result of Complete blood count")
    expect(dialog.get_by_text("The platelet count does not match the smear.")).to_be_visible()
    look("answer")
    dialog.get_by_role("link", name="Confirm result", exact=True).press("Enter")
    dialog = dialog_of(page, "Confirm result of Complete blood count")
    expect(dialog.get_by_text("252", exact=True)).to_be_visible()
    field(dialog, "Reason for confirming").fill("Counted again on a second smear.")
    look("confirm")
    dialog.get_by_role("button", name="Confirm result", exact=True).press("Enter")
    expect(page.get_by_text(re.compile("^Result confirmed."))).to_be_visible()
    expect(page).to_have_url(re.compile(r"/clinical/to-perform/\?returned=yes$"))
    expect(count).to_have_count(0)

    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    rubella = panel.get_by_role("row", name=re.compile("RUB-G"))
    expect(rubella).to_contain_text("Result returned")
    expect(panel.get_by_role("row", name=re.compile("CBC"))).to_contain_text("Confirmed unchanged")
    look("case with a returned result")
    rubella.get_by_role("link", name=re.compile("^Answer return")).press("Enter")
    dialog = dialog_of(page, "Correct result of Rubella IgG")
    pick(field(dialog, "Rubella IgG"), label="Nonreactive")
    field(dialog, "Reason for correction").fill("The strip of another tube was read.")
    dialog.get_by_role("button", name="Save correction", exact=True).press("Enter")
    expect(page.get_by_text("Result corrected.", exact=True)).to_be_visible()
    expect(rubella).to_contain_text("Result corrected")
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("case after")

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/clinical/to-review/")
    expect(page.get_by_role("link", name=re.compile("^Review result"))).to_have_count(2)
    count.get_by_role("link", name=re.compile("^Review result")).press("Enter")
    dialog = dialog_of(page, "Review result of Complete blood count")
    expect(dialog.get_by_text("Counted again on a second smear.")).to_be_visible()
    look("review of the answer")
    dialog.get_by_role("button", name="Mark reviewed", exact=True).press("Enter")
    expect(page.get_by_text("Result marked reviewed.", exact=True)).to_be_visible()
    assert not problems, "\n".join(problems)


def finish(case):
    """Record and review what the demonstration left waiting: glucose, the corrected count and the
    returned rubella result, which stands."""
    recorder = User.objects.get(username="demo_histotechnologist")
    reviewer = User.objects.get(username="demo_supervisor")
    glucose = ClinicalOrder.objects.get(part__case=case, test__code="GLU")
    (line,) = glucose.ordered["fields"]
    results.record_result(
        actor=recorder,
        case_id=case.pk,
        order_id=glucose.pk,
        expected=0,
        values={line["id"]: Decimal("5.4")},
    )
    count = ClinicalOrder.objects.get(part__case=case, test__code="CBC")
    rubella = ClinicalOrder.objects.get(part__case=case, test__code="RUB-G")
    results.confirm_result(
        actor=recorder,
        case_id=case.pk,
        order_id=rubella.pk,
        result=1,
        steps=1,
        reason="Read again: the result stands.",
    )
    for order, latest, steps in ((glucose, 1, 0), (count, 2, 0), (rubella, 1, 2)):
        reviews.review_result(
            actor=reviewer, case_id=case.pk, order_id=order.pk, result=latest, steps=steps
        )


def test_the_report_of_a_clinical_case_is_signed(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    number = f"{case.number}-R1"
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(f"/cases/{case.pk}/")
    header = page.locator(".vr-page-actions")
    header.get_by_role("link", name="Sign out", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=f"Sign out {case.number}")).to_be_visible()
    waiting = page.get_by_text(re.compile("^Each test needs a reviewed result"))
    expect(waiting).to_contain_text("(specimen A)")
    expect(waiting).to_contain_text("(specimen B)")
    expect(waiting).to_contain_text("(specimen E)")
    expect(page.get_by_text("Waiting for a reviewed result.")).to_have_count(3)
    look("waiting")

    finish(case)
    page.reload()
    given = page.get_by_role("region", name="Clinical results", exact=True)
    expect(given.get_by_role("heading", level=3)).to_have_count(5)
    expect(given).to_contain_text("More than 120.0")
    expect(given).to_contain_text("Cannot be given")
    look("sign")
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=number)).to_be_visible()
    expect(page.get_by_role("region", name="Clinical results", exact=True)).to_contain_text("5.4")
    look("version")

    page.get_by_role("link", name=case.number, exact=True).first.press("Enter")
    expect(page).to_have_url(re.compile(f"/cases/{case.pk}/$"))
    versions = page.get_by_role("region", name="Report versions")
    expect(versions.get_by_role("link", name=number, exact=True)).to_be_visible()
    expect(header.get_by_role("link", name="Sign out", exact=True)).to_have_count(0)
    look("signed case")
    assert not problems, "\n".join(problems)


def test_a_case_ready_to_sign_is_found_signed_and_leaves_the_list(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([READY])[READY]
    sign_in(page, "demo_pathologist", demo.password)
    figure = page.locator('[data-figure="clinical_cases_ready_to_sign"]')
    expect(figure).to_contain_text("Clinical cases ready to sign")
    figure.press("Enter")
    expect(page).to_have_url(re.compile("/reports/clinical-to-sign/$"))
    tabs = page.get_by_role("navigation", name="Worklist", exact=True)
    expect(tabs.get_by_role("link")).to_have_count(6)
    expect(tabs.get_by_role("link", name="Clinical cases", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    listed = page.get_by_role("table", name="Clinical cases ready to sign", exact=True)
    expect(listed.locator("tbody tr")).to_have_count(1)
    look("ready to sign")
    if view.phone:
        check_list_layout(page, "ready to sign", view.viewport, problems)
    listed.get_by_role("link", name=case.number, exact=True).press("Enter")
    expect(page).to_have_url(re.compile(f"/cases/{case.pk}/$"))
    page.locator(".vr-page-actions").get_by_role("link", name="Sign out", exact=True).press("Enter")
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    page.goto("/reports/clinical-to-sign/")
    expect(page.get_by_text("No clinical cases ready to sign")).to_be_visible()
    look("nothing to sign")
    assert not problems, "\n".join(problems)


def test_a_signed_result_is_corrected_in_an_amendment(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    first, second = f"{case.number}-R1", f"{case.number}-R2"
    finish(case)
    AmendmentCategory.objects.get_or_create(code="EXAMPLE", defaults={"name": "Example result"})
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(f"/reports/cases/{case.pk}/sign/")
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=first)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    glucose = panel.get_by_role("row", name=re.compile("GLU"))
    expect(glucose.get_by_text("Not in the signed report")).to_have_count(0)
    glucose.get_by_role("link", name=re.compile("^Correct result")).press("Enter")
    dialog = dialog_of(page, "Correct result of Glucose")
    expect(dialog.get_by_text(re.compile("^It keeps the earlier result"))).to_be_visible()
    dialog.get_by_role("textbox").first.fill("4.5")
    field(dialog, "Reason for correction").fill("Two digits were swapped.")
    look("correct a signed result")
    dialog.get_by_role("button", name="Save correction", exact=True).press("Enter")
    expect(page.get_by_text(re.compile("^The signed report does not change"))).to_be_visible()
    expect(glucose).to_contain_text("Not in the signed report")
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("corrected case")

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/clinical/to-review/")
    waiting = page.get_by_role("row", name=re.compile("GLU"))
    expect(waiting).to_contain_text("Report signed")
    look("list")
    waiting.get_by_role("link", name=re.compile("^Review result")).press("Enter")
    dialog = dialog_of(page, "Review result of Glucose")
    look("review")
    dialog.get_by_role("button", name="Mark reviewed", exact=True).press("Enter")
    expect(page.get_by_text(re.compile("^The signed report still gives"))).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_pathologist", demo.password)
    figure = page.locator('[data-figure="corrected_results_without_amendment"]')
    expect(figure).to_contain_text("Corrected results waiting for an amendment")
    figure.press("Enter")
    expect(page).to_have_url(re.compile("/reports/corrected-results/$"))
    tabs = page.get_by_role("navigation", name="Worklist", exact=True)
    expect(tabs.get_by_role("link", name="Corrected results", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    listed = page.get_by_role("table", name="Corrected results", exact=True)
    expect(listed.locator("tbody tr")).to_have_count(1)
    look("corrected results")
    if view.phone:
        check_list_layout(page, "corrected results", view.viewport, problems)
    listed.get_by_role("link", name=first, exact=True).press("Enter")
    pick(field(page, "Category"), label="Example result (EXAMPLE)")
    field(page, "Reason").fill("The glucose result was recorded wrongly.")
    page.get_by_role("button", name="Open amendment", exact=True).press("Enter")
    shown = page.get_by_role("group", name="Corrected clinical results", exact=True)
    expect(shown).to_contain_text("Glucose: 5.4")
    expect(shown).to_contain_text("Glucose: 4.5")
    expect(shown).to_contain_text("Two digits were swapped.")
    look("amendment draft")
    pick(
        field(page, "Result of Glucose (specimen A)"), label=["Use the corrected result (result 2)"]
    )
    page.get_by_role("button", name="Save changes", exact=True).press("Enter")
    expect(page.get_by_text("Draft revision 2", exact=True)).to_be_visible()
    page.get_by_role("button", name="Review amendment", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Corrected results", exact=True)).to_be_visible()
    look("amendment review")
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Sign amendment", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=second)).to_be_visible()
    given = page.get_by_role("region", name="Clinical results", exact=True)
    expect(given).to_contain_text(f"Corrected in {second}. Earlier values:")
    look("amended version")
    page.goto(f"/cases/{case.pk}/")
    expect(panel).to_contain_text("Result reviewed")
    expect(panel.get_by_text("Not in the signed report")).to_have_count(0)
    page.goto("/reports/corrected-results/")
    expect(page.get_by_text("No corrected results waiting for an amendment")).to_be_visible()
    look("no corrected results")
    assert not problems, "\n".join(problems)


def test_a_result_is_flagged_and_the_call_recorded(page: Page, demo, view: View):
    problems = []
    look = looker(page, view, problems)
    case = demo_cases([CASE])[CASE]
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(f"/cases/{case.pk}/")
    panel = page.get_by_role("region", name=re.compile("^Clinical tests"))
    clotting = panel.get_by_role("row", name=re.compile("Prothrombin"))
    expect(clotting).to_contain_text("Flagged, no call recorded")
    expect(clotting.get_by_role("link", name=re.compile("^Flag result"))).to_have_count(0)
    count = panel.get_by_role("row", name=re.compile("CBC"))
    count.get_by_role("link", name=re.compile("^Flag result")).press("Enter")
    dialog = dialog_of(page, "Flag clinical result")
    chosen = native_select(field(dialog, "Result"))
    expect(chosen.locator("option:checked")).to_contain_text("(CBC), specimen B")
    look("flag")
    dialog.get_by_role("button", name="Flag clinical result", exact=True).press("Enter")
    expect(page.get_by_text("Clinical result flagged.", exact=True)).to_be_visible()
    expect(page).to_have_url(re.compile(f"/reports/cases/{case.pk}/call-log/$"))
    findings = page.get_by_role("region", name=re.compile("^Significant findings"))
    expect(findings.get_by_text("Outstanding", exact=True)).to_have_count(2)
    expect(findings).to_contain_text("(CBC), specimen B")
    look("call log")

    page.get_by_role("link", name="Record communication", exact=True).press("Enter")
    dialog = dialog_of(page, "Record communication")
    flag = CallEntry.objects.get(case=case, description__contains="(CBC)")
    about = native_select(field(dialog, "About")).locator(f'option[value="{flag.pk}"]')
    pick(field(dialog, "About"), label=about.text_content())
    caller = User.objects.get(username="demo_histotechnologist")
    pick(field(dialog, "Told by"), label=speaker_label(caller))
    clinician = available_affiliations(caller, case.pk).first()
    pick(field(dialog, "Clinician told"), label=clinician_label(clinician))
    pick(field(dialog, "Method"), label="Phone")
    field(dialog, "Use the finding’s exact flag time").check()
    field(dialog, "What was communicated").fill("Discussed the synthetic result.")
    pick(field(dialog, "Read back"), label="Yes")
    dialog.get_by_role("button", name="Record communication", exact=True).press("Enter")
    expect(page.get_by_text("Communication recorded.", exact=True)).to_be_visible()
    expect(findings.get_by_text("Outstanding", exact=True)).to_have_count(1)
    page.goto(f"/cases/{case.pk}/")
    expect(count).to_contain_text("Flagged, call recorded")
    for wrap in panel.locator(".vr-table-wrap").all():
        assert wrap.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
    look("case")

    # The one still waiting is found from the results to review, and by the pathologist's figure.
    page.goto("/clinical/to-review/")
    look("results to review")
    page.get_by_role("link", name="Outstanding findings", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(r"/reports/outstanding-findings/\?scope=clinical$"))
    rows = page.locator("main .vr-row-link")
    expect(rows).to_have_text([case.number])
    look("outstanding")
    page.context.clear_cookies()
    sign_in(page, "demo_pathologist", demo.password)
    figure = page.locator('[data-figure="clinical_findings_without_call"]')
    expect(figure).to_contain_text("Clinical findings without a call")
    figure.press("Enter")
    expect(rows).to_have_text([case.number])
    rows.first.press("Enter")
    findings.get_by_role("link", name=re.compile("^Retract finding")).first.press("Enter")
    dialog = dialog_of(page, "Retract finding")
    expect(dialog).to_contain_text("Prothrombin")
    look("retract")
    field(dialog, "Reason").fill("Flagged for the demonstration only.")
    dialog.get_by_role("button", name="Retract finding", exact=True).press("Enter")
    expect(page.get_by_text("Significant finding retracted.", exact=True)).to_be_visible()
    page.goto("/reports/outstanding-findings/?scope=clinical")
    expect(page.get_by_text("No outstanding findings", exact=True)).to_be_visible()
    look("nothing outstanding")
    assert not problems, "\n".join(problems)


def test_each_form_opens_by_its_address_and_cancel_leaves_it(page: Page, demo):
    case = demo_cases([CASE])[CASE]
    order = ClinicalOrder.objects.get(part__case=case, test__code="GLU")
    counted = ClinicalOrder.objects.get(part__case=case, test__code="CBC")
    returned = ClinicalOrder.objects.get(part__case=case, test__code="RUB-G")
    record = f"/cases/{case.pk}/"
    sign_in(page, "demo_client_services", demo.password)
    forms = {
        "clinical:order": (
            f"/clinical/cases/{case.pk}/specimens/{order.part_id}/order/",
            "Order tests on specimen A",
            "Order tests",
        ),
        "clinical:cancel": (
            f"/clinical/cases/{case.pk}/orders/{order.pk}/cancel/",
            "Cancel test order",
            "Cancel order",
        ),
    }
    for path, title, primary in forms.values():
        check_direct_form_dialog(page, path, title=title, destination=record, primary=primary)
    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    check_direct_form_dialog(
        page,
        f"/clinical/cases/{case.pk}/orders/{order.pk}/result/",
        title=f"Record result of {order.ordered['name']}",
        destination=record,
        primary="Record result",
    )
    check_direct_form_dialog(
        page,
        f"/clinical/cases/{case.pk}/orders/{returned.pk}/confirm/",
        title=f"Confirm result of {returned.ordered['name']}",
        destination=record,
        primary="Confirm result",
    )
    check_direct_form_dialog(
        page,
        f"/reports/cases/{case.pk}/call-log/findings/flag-result/",
        title="Flag clinical result",
        destination=f"/reports/cases/{case.pk}/call-log/",
        primary="Flag clinical result",
    )
    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    check_direct_form_dialog(
        page,
        f"/clinical/cases/{case.pk}/orders/{counted.pk}/review/",
        title=f"Review result of {counted.ordered['name']}",
        destination=record,
        primary="Mark reviewed",
    )
    check_direct_form_dialog(
        page,
        f"/clinical/cases/{case.pk}/orders/{counted.pk}/return/",
        title=f"Return result of {counted.ordered['name']}",
        destination=record,
        primary="Return result",
    )
    checked = {
        *forms,
        *(f"clinical:{name}" for name in ("result", "review", "return", "confirm")),
        "reports:finding_flag_result",
    }
    assert checked == CLINICAL_ORDER_DIALOGS
