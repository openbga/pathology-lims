"""The case review, bench and signed follow-up use the same exact output."""

from urllib.parse import urlencode, urlsplit

import pytest
from django.urls import resolve, reverse
from helpers import field, native_select, pick
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_processing import assert_phone

from accounts.models import User
from cases.models import Case
from catalog.selectors import current_revision
from catalog.services import create_stain
from further_work import selectors, services
from further_work.models import EventKind, Kind, Order
from reports.models import ReportVersion

pytestmark = pytest.mark.django_db(transaction=True)

FURTHER_WORK_DIALOGS = {
    f"further_work:{name}"
    for name in (
        "order",
        "produce",
        "stain",
        "check",
        "start",
        "scan",
        "end",
        "cancel",
        "invalidate",
        "abandon",
    )
}


def _dialog(page, name):
    result = page.locator("#vr-form-dialog")
    expect(result.get_by_role("heading", name=name, exact=True)).to_be_visible()
    expect(result.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    expect(result.locator(":focus")).to_be_visible()
    return result


def _open(page, name, view, covered):
    link = page.get_by_role("link", name=name, exact=True)
    href = link.get_attribute("href")
    route = resolve(urlsplit(href).path).view_name
    if route not in covered:
        page.goto(href)
        direct = _dialog(page, name)
        expect(direct.get_by_role("heading", level=1)).to_have_count(1)
        expect(
            direct.locator(
                "form.vr-form :is(input, select, textarea, button):enabled:visible"
            ).first
        ).to_be_visible()
        cancel = direct.get_by_role("link", name="Cancel", exact=True)
        destination = cancel.evaluate("link => link.href")
        cancel.click()
        expect(direct).to_be_hidden()
        expect(page).to_have_url(destination)
        expect(page.locator("main#main")).to_be_visible()
        covered.add(route)
    link.focus()
    page.keyboard.press("Enter")
    dialog = _dialog(page, name)
    assert_phone(page, view, name)
    return dialog


def _pick_order(dialog, block, kind, reason, revision=None):
    pick(field(dialog, "Source"), f"block:{block.pk}")
    pick(field(dialog, "Kind of work"), kind)
    if revision:
        pick(field(dialog, "Stain revision"), str(revision.pk))
    field(dialog, "Reason").fill(reason)


def _submit(dialog, title):
    dialog.get_by_role("button", name=title, exact=True).click()
    expect(dialog).to_be_hidden()


def _switch(page, sign_in_as, role, path):
    page.context.clear_cookies()
    sign_in_as(role)
    response = page.goto(path)
    assert response is not None and response.ok


def test_pathologist_and_bench_follow_one_order_in_each_mode(page, view, sign_in_as, demo):
    covered = set()
    case = Case.objects.get(submitter_reference="DEMO-REQ-003")
    draft = case.diagnoses.get()
    block = case.parts.get(sequence=1).blocks.first()
    supervisor = User.objects.get(username="demo_supervisor")
    revision = current_revision(
        create_stain(
            actor=supervisor,
            code="E2E-FW",
            name="Example further-work catalog entry",
            kind=Kind.SPECIAL,
            needs_control=True,
        )
    )
    review_url = reverse("signout:case", args=[case.pk])
    order_url = reverse("further_work:order", args=[case.pk])
    sign_in_as("pathologist")
    page.goto(review_url)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)

    # The order opens in its own tab from a live draft. Closing it leaves the typed text intact.
    draft_url = reverse("signout:diagnosis-edit", args=[case.pk, draft.pk])
    page.goto(draft_url)
    editor = page.locator("#vr-form-dialog")
    text = field(editor, "Diagnosis")
    text.fill("Synthetic draft still being edited.")
    with page.expect_popup() as opened:
        editor.get_by_role("link", name="Order further work (opens in a new tab)").click()
    ordering = opened.value
    ordering.wait_for_load_state()
    expect(_dialog(ordering, "Order further work")).to_be_visible()
    ordering.close()
    expect(text).to_have_value("Synthetic draft still being edited.")
    page.goto(review_url)

    dialog = _open(page, "Order further work", view, covered)
    dialog.locator("[data-vr-documentation-toggle]").click()
    assert help_id(page) == "further-work-order"
    expect(page.locator("#vr-documentation")).to_contain_text("Stain revision")
    page.get_by_role("button", name="Close documentation").click()
    _pick_order(dialog, block, Kind.UNSTAINED, "Example initial request.")
    _submit(dialog, "Order further work")
    first = Order.objects.get(case=case, sequence=1)
    expect(page.get_by_role("heading", name=f"{case.number}-FWORK-1", level=1)).to_be_visible()
    first_url = reverse("further_work:detail", args=[case.pk, first.pk])
    dialog = _open(page, "Cancel order", view, covered)
    field(dialog, "Reason").fill("Example source selection was superseded.")
    _submit(dialog, "Cancel order")
    expect(page.get_by_text("Order cancelled", exact=True).first).to_be_visible()

    page.goto(review_url)
    dialog = _open(page, "Order further work", view, covered)
    _pick_order(dialog, block, Kind.UNSTAINED, "Example replacement request.")
    pick(field(dialog, "Replaces order"), str(first.pk))
    _submit(dialog, "Order further work")
    second = Order.objects.get(case=case, sequence=2)
    second_url = reverse("further_work:detail", args=[case.pk, second.pk])
    expect(page.get_by_role("link", name=f"{case.number}-FWORK-1", exact=True)).to_have_attribute(
        "href", first_url
    )
    _switch(page, sign_in_as, "histotechnologist", second_url)
    dialog = _open(page, "Record output", view, covered)
    expect(
        dialog.get_by_text("Recording this unstained output completes the order.")
    ).to_be_visible()
    _submit(dialog, "Record output")
    expect(page.get_by_text("Order completed", exact=True)).to_be_visible()
    assert second.events.get(kind=EventKind.COMPLETED).slide_id
    assert_phone(page, view, "Completed order")

    _switch(page, sign_in_as, "pathologist", review_url)
    page.locator(".vr-page-actions").get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).click()
    target = ReportVersion.objects.get(report__case=case, sequence=1)
    expect(page.get_by_role("heading", name=target.number, level=1)).to_be_visible()

    page.goto(f"{order_url}?{urlencode({'target': target.pk})}")
    dialog = _dialog(page, "Order further work")
    expect(native_select(field(dialog, "Report version"))).to_have_value(str(target.pk))
    page.goto(order_url)
    dialog = _dialog(page, "Order further work")
    reason = "Example follow-up request."
    _pick_order(dialog, block, Kind.SPECIAL, reason, revision)
    dialog.get_by_role("button", name="Order further work", exact=True).press("Enter")
    expect(dialog.locator("#id_target_id_error")).to_have_text("Choose a report version.")
    expect(field(dialog, "Report version")).to_be_focused()
    expect(field(dialog, "Reason")).to_have_value(reason)
    expect(native_select(field(dialog, "Source"))).to_have_value(f"block:{block.pk}")
    expect(native_select(field(dialog, "Kind of work"))).to_have_value(Kind.SPECIAL)
    expect(native_select(field(dialog, "Stain revision"))).to_have_value(str(revision.pk))
    pick(field(dialog, "Report version"), str(target.pk))
    _submit(dialog, "Order further work")
    third = Order.objects.get(case=case, sequence=3)
    followup_url = reverse("further_work:detail", args=[case.pk, third.pk])
    output = f"{case.number}-FWORK-3-1"

    _switch(page, sign_in_as, "supervisor", followup_url)
    expect(page.get_by_role("link", name="Cancel order")).to_have_count(0)
    _submit(_open(page, "Record output", view, covered), "Record output")
    _submit(_open(page, "Record staining", view, covered), "Record staining")
    dialog = _open(page, "Start stain run", view, covered)
    field(dialog, "Stainer").fill("Example instrument")
    pick(field(dialog, "Is this run fluorescent?"), "no")
    _submit(dialog, "Start stain run")

    dialog = _open(page, "Abandon stain run", view, covered)
    field(dialog, "Reason").fill("Example run was stopped before a match.")
    _submit(dialog, "Abandon stain run")

    dialog = _open(page, "Start stain run", view, covered)
    field(dialog, "Stainer").fill("Example instrument")
    pick(field(dialog, "Is this run fluorescent?"), "no")
    _submit(dialog, "Start stain run")
    dialog = _open(page, "Check output identifier", view, covered)
    field(dialog, "Output identifier").fill("EXAMPLE-MISMATCH")
    _submit(dialog, "Check output identifier")
    expect(page.get_by_text("Identifier · Did not match", exact=True)).to_be_visible()
    expect(page.get_by_text("EXAMPLE-MISMATCH", exact=True)).to_have_count(0)

    dialog = _open(page, "Check output identifier", view, covered)
    field(dialog, "Output identifier").fill(output)
    _submit(dialog, "Check output identifier")
    dialog = _open(page, "End stain run", view, covered)
    field(dialog, "Control slide reference").fill("EXAMPLE-CONTROL")
    pick(field(dialog, "Reaction"), "acceptable")
    _submit(dialog, "End stain run")
    _submit(_open(page, "Complete order", view, covered), "Complete order")
    expect(page.get_by_text("Awaiting addendum", exact=True)).to_be_visible()

    _switch(page, sign_in_as, "pathologist", followup_url)
    completion = third.events.get(kind=EventKind.COMPLETED)
    add_url = reverse("reports:add_addendum", args=[target.number])
    expect(page.get_by_role("link", name="Add addendum", exact=True)).to_have_attribute(
        "href", f"{add_url}?completion={completion.pk}"
    )
    open_help(page)
    assert help_id(page) == "further-work-detail"
    expect(page.locator("#vr-documentation")).to_contain_text("Withdraw completion")
    page.get_by_role("button", name="Close documentation").click()

    page.get_by_role("link", name="Add addendum", exact=True).click()
    expect(page.get_by_text(output, exact=True)).to_be_visible()
    field(page, "Addendum text").fill("Synthetic addendum.")
    field(page, "Further-work results").fill("Synthetic output results.")
    page.get_by_role("button", name="Review addendum", exact=True).click()
    expect(page.get_by_text(f"Further work {case.number}-FWORK-3, output {output}")).to_be_visible()
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Sign addendum", exact=True).click()
    expect(page.get_by_role("heading", name=f"{case.number}-R2", level=1)).to_be_visible()
    issued = ReportVersion.objects.get(further_completion=completion)
    assert issued.supplements_id == target.pk
    page.get_by_role("link", name=f"{case.number}-FWORK-3", exact=True).click()
    expect(page.get_by_text("Reported", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=issued.number, exact=True)).to_be_visible()

    # A separate unreported completion can still be withdrawn and made available for a new output.
    pathologist = User.objects.get(username="demo_pathologist")
    fourth = services.place(
        actor=pathologist,
        case_id=case.pk,
        token=selectors.options(pathologist, case.pk).token,
        source=f"block:{block.pk}",
        kind=Kind.UNSTAINED,
        reason="Example separate request.",
        target_id=target.pk,
    )
    services.produce(
        actor=supervisor,
        case_id=case.pk,
        order_id=fourth.pk,
        token=selectors.detail(supervisor, case.pk, fourth.pk).tokens["produce"],
    )
    page.goto(reverse("further_work:detail", args=[case.pk, fourth.pk]))
    dialog = _open(page, "Withdraw completion", view, covered)
    field(dialog, "Reason").fill("Example follow-up needs a fresh output.")
    _submit(dialog, "Withdraw completion")
    expect(page.get_by_role("link", name="Add addendum", exact=True)).to_have_count(0)
    expect(page.get_by_text(f"{case.number}-FWORK-4-2", exact=True)).to_be_visible()
    assert covered == FURTHER_WORK_DIALOGS
    assert page.console_errors == []
