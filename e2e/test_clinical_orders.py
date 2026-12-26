"""Order a clinical test on a specimen of the demonstration's clinical case and cancel an order:
with the keyboard, at desktop and phone widths in both themes. Synthetic data only."""

import re

import pytest
from accessibility import violations
from conftest import View
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import Page, expect
from test_external_systems import dialog_of
from test_phone_layout import check

from cases.seed import demo_cases
from clinical.models import ClinicalOrder

pytestmark = pytest.mark.django_db(transaction=True)

CASE = "DEMO-REQ-CLIN-01"
CLINICAL_ORDER_DIALOGS = {"clinical:order", "clinical:cancel"}


def test_a_test_is_ordered_and_an_order_cancelled(page: Page, demo, view: View):
    problems = []

    def look(where):
        assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
        problems.extend(f"{where}: {problem}" for problem in violations(page))
        if view.phone:
            check(page, where, problems)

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


def test_each_form_opens_by_its_address_and_cancel_leaves_it(page: Page, demo):
    case = demo_cases([CASE])[CASE]
    order = ClinicalOrder.objects.get(part__case=case, test__code="GLU")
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
    assert set(forms) == CLINICAL_ORDER_DIALOGS
    for path, title, primary in forms.values():
        check_direct_form_dialog(page, path, title=title, destination=record, primary=primary)
