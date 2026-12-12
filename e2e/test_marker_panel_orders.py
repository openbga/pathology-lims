"""Review one ordered marker roster before and after sign-out."""

import pytest
from conftest import NARROW
from django.urls import resolve, reverse
from helpers import field, native_select, pick
from playwright.sync_api import expect
from test_documentation import help_id
from test_further_work import _dialog
from test_processing import assert_phone

from accounts.models import User
from cases.models import Case
from catalog.selectors import current_marker_panel, current_revision
from catalog.services import create_marker_panel, create_stain, update_procedure
from further_work import selectors, services
from further_work.models import Kind, Order
from reports.models import ReportVersion

PANEL_ORDER_DIALOGS = {"further_work:order-panel"}
PANEL_LINK = "Example marker pair (E2E-PAIR), revision 1"
PANEL_TITLE = "Order marker panel"
REASON = "Group this example request."


@pytest.fixture
def panel_review(demo):
    case = Case.objects.get(submitter_reference="DEMO-REQ-003")
    supervisor = User.objects.get(username="demo_supervisor")
    stains = []
    for code, name, kind in [
        ("E2E-ISH", "Example probe", Kind.ISH),
        ("E2E-IHC", "Example marker", Kind.IHC),
    ]:
        stains.append(
            current_revision(create_stain(actor=supervisor, code=code, name=name, kind=kind))
        )
    panel = current_marker_panel(
        create_marker_panel(
            actor=supervisor,
            code="E2E-PAIR",
            name="Example marker pair",
            member_revision_ids=[stain.pk for stain in stains],
        )
    )
    return case, panel, supervisor


def _open_panel(page, view):
    page.get_by_role("link", name="Order further work", exact=True).first.press("Enter")
    order = _dialog(page, "Order further work")
    order.get_by_role("link", name=PANEL_LINK, exact=True).press("Enter")
    dialog = _dialog(page, PANEL_TITLE)
    assert_phone(page, view, PANEL_TITLE)
    return dialog


def _open_panel_help(page, dialog):
    dialog.locator("[data-vr-documentation-toggle]").press("Enter")
    assert help_id(page) == "further-work-order-panel"
    expect(page.locator("#vr-documentation")).to_contain_text("Markers in order")
    page.get_by_role("button", name="Close documentation").press("Enter")


def test_panel_keeps_its_roster_and_independent_orders_in_each_mode(
    page, view, sign_in_as, demo, panel_review
):
    case, panel, supervisor = panel_review
    part = case.parts.get(sequence=1)
    source = f"block:{part.blocks.first().pk}"
    order_url = reverse("further_work:order", args=[case.pk])
    panel_url = reverse("further_work:order-panel", args=[case.pk, panel.pk])
    review_url = reverse("signout:case", args=[case.pk])
    assert resolve(panel_url).view_name in PANEL_ORDER_DIALOGS
    sign_in_as("pathologist")
    page.goto(panel_url)
    direct = _dialog(page, PANEL_TITLE)
    expect(direct.get_by_role("heading", level=1)).to_have_count(1)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    direct.get_by_role("link", name="Cancel", exact=True).press("Enter")
    expect(page).to_have_url(order_url)
    expect(_dialog(page, "Order further work").get_by_role("link", name=PANEL_LINK)).to_be_visible()

    page.goto(review_url)
    dialog = _open_panel(page, view)
    roster = dialog.get_by_role("region", name="Markers in order")
    expect(roster.get_by_role("listitem")).to_have_text(
        [
            "Example probe (E2E-ISH), In situ hybridization, revision 1",
            "Example marker (E2E-IHC), Immunohistochemistry, revision 1",
        ]
    )
    expect(
        native_select(field(dialog, "Source")).locator(f"option[value='{source}']")
    ).to_contain_text(
        f"Part A, revision {part.revision} · {part.procedure.name} ({part.procedure.code})"
    )
    expect(field(dialog, "Report version")).to_have_count(0)
    expect(dialog.locator("[data-vr-kept]")).to_have_count(0)
    _open_panel_help(page, dialog)
    field(dialog, "Reason").fill(REASON)
    submit = dialog.get_by_role("button", name=PANEL_TITLE, exact=True)
    submit.press("Enter")
    expect(field(dialog, "Source")).to_be_focused()
    expect(field(dialog, "Reason")).to_have_value(REASON)
    pick(field(dialog, "Source"), source)
    update_procedure(
        actor=supervisor,
        procedure_id=part.procedure_id,
        expected_revision=part.procedure.revision,
        name="Revised example procedure",
        reason="Clarify the synthetic example.",
    )
    submit.press("Enter")
    expect(dialog.get_by_text("Review the case again", exact=True)).to_be_visible()
    expect(field(dialog, "Reason")).to_have_count(0)
    assert not Order.objects.filter(case=case).exists()
    # The warning is visible while the dialog body is still inert during the swap.
    dialog = _dialog(page, PANEL_TITLE)
    reload_link = dialog.get_by_role("link", name="Reload panel form", exact=True)
    reload_link.focus()
    expect(reload_link).to_be_focused()
    page.keyboard.press("Enter")
    dialog = _dialog(page, PANEL_TITLE)
    expect(
        native_select(field(dialog, "Source")).locator(f"option[value='{source}']")
    ).to_contain_text("Revised example procedure")
    pick(field(dialog, "Source"), source)
    field(dialog, "Reason").fill(REASON)
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    first, second = Order.objects.filter(case=case).order_by("sequence")
    first_number = f"{case.number}-FWORK-1"
    second_number = f"{case.number}-FWORK-2"
    main = page.get_by_role("main")
    expect(main.get_by_role("heading", level=1, name=first_number)).to_be_visible()
    expect(main).to_contain_text("Revised example procedure")
    expect(main).to_contain_text("1 of 2")
    assert_phone(page, view, "Panel order history")
    main.get_by_role("link", name=second_number, exact=True).press("Enter")
    expect(main.get_by_role("heading", level=1, name=second_number)).to_be_visible()
    expect(main).to_contain_text("2 of 2")
    page.goto(review_url)
    expect(main.get_by_text("Panel " + PANEL_LINK, exact=False)).to_have_count(2)
    expect(main).not_to_contain_text(REASON)
    assert_phone(page, view, "Case review with panel orders")

    pathologist = User.objects.get(username="demo_pathologist")
    for member in (first, second):
        services.cancel(
            actor=pathologist,
            case_id=case.pk,
            order_id=member.pk,
            token=selectors.detail(pathologist, case.pk, member.pk).tokens["cancel"],
            reason="Synthetic request may close.",
        )
    page.reload()
    page.locator(".vr-page-actions").get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).press("Enter")
    version = ReportVersion.objects.get(report__case=case, sequence=1)
    expect(main.get_by_role("heading", level=1, name=version.number)).to_be_visible()
    dialog = _open_panel(page, view)
    expect(native_select(field(dialog, "Report version"))).to_have_value("")
    pick(field(dialog, "Source"), source)
    field(dialog, "Reason").fill(REASON)
    submit.press("Enter")
    expect(dialog.locator("#id_target_id_error")).to_have_text("Choose a report version.")
    expect(field(dialog, "Report version")).to_be_focused()
    expect(field(dialog, "Reason")).to_have_value(REASON)
    expect(native_select(field(dialog, "Source"))).to_have_value(source)
    pick(field(dialog, "Report version"), str(version.pk))
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    expect(main.get_by_role("heading", level=1, name=f"{case.number}-FWORK-3")).to_be_visible()
    expect(main.get_by_role("link", name=version.number, exact=True)).to_be_visible()
    assert list(
        Order.objects.filter(target=version).order_by("sequence").values_list("kind", flat=True)
    ) == [
        Kind.ISH,
        Kind.IHC,
    ]
    assert page.console_errors == []


def test_plain_page_panel_review_and_post_work_without_javascript(
    browser, page, live_server, sign_in_as, panel_review
):
    case, panel, _supervisor = panel_review
    sign_in_as("pathologist")
    context = browser.new_context(
        base_url=live_server.url,
        java_script_enabled=False,
        viewport=NARROW,
        storage_state=page.context.storage_state(),
    )
    try:
        plain = context.new_page()
        plain.goto(reverse("further_work:order", args=[case.pk]))
        plain.get_by_role("link", name=PANEL_LINK, exact=True).press("Enter")
        expect(plain).to_have_url(reverse("further_work:order-panel", args=[case.pk, panel.pk]))
        main = plain.get_by_role("main")
        expect(main.get_by_role("heading", name=PANEL_TITLE, level=1)).to_be_visible()
        main.get_by_label("Source", exact=False).select_option(index=1)
        field(main, "Reason").fill(REASON)
        main.get_by_role("button", name=PANEL_TITLE, exact=True).press("Enter")
        expect(main.get_by_role("heading", name=f"{case.number}-FWORK-1", level=1)).to_be_visible()
        expect(main.get_by_role("link", name=f"{case.number}-FWORK-2", exact=True)).to_be_visible()
        assert Order.objects.filter(case=case).count() == 2
    finally:
        context.close()
