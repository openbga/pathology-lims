"""Report a completed order on the closed demo case, preserving the original issue."""

import json

import pytest
from conftest import View
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import switch_to
from test_documentation import help_id, open_help
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import download
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def help_for(page, page_id, wording):
    open_help(page)
    assert help_id(page) == page_id
    panel = page.locator("#vr-documentation")
    expect(panel).to_contain_text(wording)
    panel.get_by_role("button", name="Close documentation").press("Enter")


def test_ordered_results_are_reviewed_and_signed_once(page: Page, demo, view: View, mailoutbox):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from further_work import links, selectors
    from further_work import services as work
    from further_work.models import Order
    from reports.models import ADDENDUM_RESULTS_MAX, ReportFile, ReportVersion
    from reports.tests.further_addenda import REASON, RESULTS, TEXT, request_for, step

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    bench = User.objects.get(username="demo_histotechnologist")
    order = work.place(**request_for(signer, case))
    sign_in(page, signer.username, demo.password)
    page.goto(reverse("reports:sign", args=[case.pk]))
    main = page.get_by_role("main")
    expect(main).to_contain_text("Further work is open")
    expect(field(page, "Your password")).to_have_count(0)
    check_layout(page, view, "Open order blocks sign-out")
    help_for(page, "reports-sign", "Further work is open")
    work.cancel(**step(signer, order, "cancel"), reason="Demonstration cancellation.")
    page.reload()
    field(page, "Your password").fill(demo.password)
    sign_button(page).press("Enter")
    expect(main.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    original = ReportVersion.objects.get(report__case=case)
    frozen = ReportFile.objects.with_pdf().get(version=original).pdf
    facts = main.get_by_role("region", name="Report version", exact=True)
    new_order = facts.get_by_role("link", name="Order further work", exact=True)
    expect(new_order).to_have_attribute(
        "href", reverse("further_work:order", args=[case.pk], query={"target": original.pk})
    )
    check_layout(page, view, "Signed report with ordering action", links=(new_order,))
    help_for(page, "reports-version", "Order further work")

    assert_focus_ring(new_order)
    new_order.press("Enter")
    dialog = page.get_by_role("dialog", name="Order further work", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator(":focus")).to_be_visible()
    expect(native_select(field(dialog, "Report version"))).to_have_value(str(original.pk))
    pick(field(dialog, "Source"), index=1)
    pick(field(dialog, "Kind of work"), label="Unstained slide")
    field(dialog, "Reason").fill(REASON)
    dialog.get_by_role("button", name="Order further work", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Waiting for output")
    ordered = Order.objects.get(target=original)
    work.produce(**step(bench, ordered, "produce"))
    completed = selectors.detail(signer, case.pk, ordered.pk).completion_id
    selected = links.for_addendum(signer, case.pk, completed)
    page.goto(reverse("reports:version", args=[original.number]))
    open_order = facts.get_by_role("link", name=selected.number, exact=True)
    assert_focus_ring(open_order)
    check_layout(page, view, "Orders for a signed version", links=(new_order, open_order))
    open_order.press("Enter")
    expect(main).to_contain_text("Awaiting addendum")
    main.get_by_role("link", name="Add addendum", exact=True).press("Enter")
    expect(main.get_by_role("heading", level=1, name="Add addendum")).to_be_visible()
    linked = page.url
    assert linked.endswith(
        reverse("reports:add_addendum", args=[original.number], query={"completion": selected.pk})
    )
    target = main.get_by_role("region", name="Report being supplemented")
    expect(target).to_contain_text(selected.output)
    order_link = target.get_by_role("link", name=selected.number, exact=True)
    expect(main).not_to_contain_text(case.patient.family_name)
    expect(main).not_to_contain_text(REASON)
    expect(page.locator("[data-vr-kept]")).to_have_count(0)
    review = header(page).get_by_role("button", name="Review addendum")
    check_layout(page, view, "Linked addendum", primary=review, links=(order_link,))
    help_for(page, "reports-addendum", "Report one completed order")
    field(page, "Addendum text").fill(TEXT)
    review.press("Enter")
    results = field(page, "Further-work results")
    expect(results).to_have_attribute("maxlength", str(ADDENDUM_RESULTS_MAX - len(selected.prefix)))
    expect(results).to_be_focused()
    expect(results).to_have_attribute("aria-invalid", "true")
    expect(field(page, "Addendum text")).to_have_value(TEXT)
    expect(page).to_have_url(linked)
    results.fill(RESULTS)
    review.press("Enter")
    reviewed = main.get_by_role("region", name="Review addendum")
    expect(reviewed).to_contain_text(selected.prefix + RESULTS)
    main.get_by_role("button", name="Edit text").press("Enter")
    expect(results).to_have_value(RESULTS)
    expect(page).to_have_url(linked)
    review.press("Enter")
    sign = header(page).get_by_role("button", name="Sign addendum", exact=True)
    check_layout(page, view, "Review linked results", primary=sign, links=(order_link,))
    password = field(page, "Your password")
    password.fill("incorrect-for-this-journey")
    sign.press("Enter")
    expect(password).to_have_value("")
    expect(password).to_be_focused()
    expect(reviewed).to_contain_text(selected.prefix + RESULTS)
    expect(page).to_have_url(linked)
    password.fill(demo.password)
    sign.press("Enter")
    expect(main.get_by_role("heading", level=1, name=f"{case.number}-R2")).to_be_visible()
    issued = ReportVersion.objects.with_content().get(further_completion_id=selected.pk)
    assert json.loads(issued.content)["addition"]["results"] == selected.prefix + RESULTS
    assert issued.supplements_id == original.pk
    assert ReportFile.objects.with_pdf().get(version=original).pdf == frozen
    expect(facts).to_contain_text("Results from order")
    check_layout(page, view, "Issued linked addendum", links=(open_order,))
    open_order.press("Enter")
    expect(main).to_contain_text("Reported")
    expect(main).to_contain_text(issued.number)
    expect(main.get_by_role("link", name="Add addendum", exact=True)).to_have_count(0)
    page.goto(linked)
    expect(main).to_contain_text("Completion unavailable")
    expect(sign).to_have_count(0)
    check_layout(page, view, "Order already reported")

    switch_to(page, "demo_billing", demo.password)
    page.goto(reverse("reports:version", args=[issued.number]))
    expect(open_order).to_be_visible()
    expect(new_order).to_have_count(0)
    expect(main.get_by_role("link", name="Download PDF")).to_have_count(0)
    expect(main).not_to_contain_text(RESULTS)
    switch_to(page, "demo_client", demo.password)
    page.goto(reverse("portal:case", args=[case.pk]))
    expect(main).to_contain_text(issued.number)
    expect(main).not_to_contain_text(selected.number)
    expect(main).not_to_contain_text(RESULTS)
    pdf = reverse("portal:download", args=[issued.number])
    download(page, main.locator("tbody tr").filter(has=page.locator(f'a[href="{pdf}"]')), issued)
    assert not mailoutbox and not page.console_errors
