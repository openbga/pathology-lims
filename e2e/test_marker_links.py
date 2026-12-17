"""Follow an exact marker completion from the order to entry and addendum review."""

import pytest
from conftest import View
from django.urls import reverse
from helpers import field
from playwright.sync_api import Page, expect
from test_further_addendum import help_for
from test_keyboard_focus import assert_focus_ring
from test_marker_results import ends_at
from test_report_addenda import check_layout
from test_sign_out import header

pytestmark = pytest.mark.django_db(transaction=True)

RESULT = "Demonstration result for the first completed output."
WHY = "Review a newly completed demonstration output."


def test_marker_entry_and_excluded_history_on_the_order(page: Page, view: View, demo, sign_in_as):
    from accounts.models import User
    from cases.seed import demo_cases
    from catalog.services import create_stain
    from further_work.models import Order
    from further_work.tests.test_domain_followup import change
    from reports.tests.conftest import sign
    from reports.tests.test_marker_issuance import completed
    from signout.models import MarkerResultRevision

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    bench = User.objects.get(username="demo_histotechnologist")
    stain = create_stain(actor=supervisor, code="EX-WORK", name="Example marker", kind="ish")
    target = sign(signer, case, password=demo.password)
    completion = completed(signer, bench, case, target, stain)
    order = Order.objects.get(pk=completion.order_id)
    detail = reverse("further_work:detail", args=[case.pk, order.pk])
    editor = reverse("signout:marker-completion", args=[case.pk, completion.pk])
    addendum = reverse(
        "reports:add_addendum", args=[target.number], query={"completion": completion.pk}
    )

    sign_in_as("pathologist")
    page.goto(detail)
    main = page.get_by_role("main")
    entry = header(page).get_by_role("link", name="Enter marker result", exact=True)
    add = header(page).get_by_role("link", name="Add addendum", exact=True)
    expect(entry).to_have_attribute("href", editor)
    expect(add).to_have_attribute("href", addendum)
    check_layout(page, view, "Marker order awaiting addendum", primary=add, links=(entry,))
    help_for(page, "further-work-detail", "Enter marker result")
    assert_focus_ring(entry)
    entry.press("Enter")
    dialog = page.get_by_role("dialog", name="Record marker result", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(completion.output)
    field(dialog, "Result text").fill(RESULT)
    dialog.get_by_role("button", name="Save marker result", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    ends_at(page, addendum)
    expect(main.get_by_text(RESULT, exact=True)).to_be_visible()
    assert MarkerResultRevision.objects.get(completion_id=completion.pk).narrative == RESULT

    page.goto(detail)
    expect(main).not_to_contain_text(RESULT)
    change(signer, order, "invalidate", reason=WHY)
    page.reload()
    expect(entry).to_have_count(0)
    expect(add).to_have_count(0)
    excluded = main.get_by_role("region", name="Excluded marker results", exact=True)
    expect(excluded).to_contain_text("Completion withdrawn.")
    expect(excluded).to_contain_text(WHY)
    expect(excluded.get_by_role("heading", name=completion.output)).to_be_visible()
    disclosure = excluded.locator("summary")
    assert_focus_ring(disclosure)
    disclosure.press("Enter")
    expect(excluded.get_by_text(RESULT, exact=True)).to_be_visible()
    check_layout(page, view, "Excluded marker result history", links=(disclosure,))
