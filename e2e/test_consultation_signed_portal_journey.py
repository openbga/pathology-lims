"""A referring site finds outside orders and opens current and earlier signed consultations."""

import pytest
from django.urls import reverse
from helpers import grid_search, sign_in
from playwright.sync_api import expect
from test_phone_layout import open_filter_sheet
from test_portal_home import count, queue
from test_portal_reports import check_layout, download

from cases.tests.conftest import *  # noqa: F403 - synthetic accession and account fixtures
from cases.tests.conftest import PASSWORD
from clients.services import set_portal_access
from consultations.tests.arrivals import REFERENCE
from histology.tests.helpers import accession_case
from reports.models import ReportVersion
from reports.tests.amendments import amendment
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import viewer_signer as viewer_signer
from reports.tests.consultations import *  # noqa: F403 - synthetic consultation fixtures
from reports.tests.consultations import LOCAL, REVISED, diagnose

pytestmark = pytest.mark.django_db(transaction=True)


def test_referring_site_finds_both_signed_issues(
    page, lab, viewer_signer, supervisor, accessioner, consultation_args, make_user
):
    case = accession_case(actor=accessioner, **consultation_args())
    diagnose(case, viewer_signer, supervisor)
    account = make_user("consultation-browser-site", client=case.client)
    set_portal_access(
        actor=supervisor, user_id=account.pk, expected_client_id=case.client_id, sites=[case.site]
    )
    sign_in(page, account.username, PASSWORD)
    new_reports = queue(page, "new-reports")
    assert count(new_reports) == 0

    original = sign(viewer_signer, case)
    revised = amendment(viewer_signer, case, original, values=[("diagnosis:A", REVISED)])
    page.reload()
    assert count(new_reports) == 2
    new_reports.press("Enter")
    results = page.get_by_role("table", name="Reports not opened by me")
    amended_result = results.locator("tbody tr").filter(has_text=revised.number)
    amended_result.get_by_role("link", name=case.number, exact=True).press("Enter")

    versions = page.get_by_role("table", name="Signed reports")
    first, current = (
        versions.locator(f'[id="report-{item.number}"]') for item in (original, revised)
    )
    expect(first).to_contain_text("Replaced")
    expect(current).to_contain_text("Current shared findings")
    expect(versions).not_to_contain_text(LOCAL)
    expect(versions).not_to_contain_text(REVISED)
    first.get_by_role("link", name=revised.number, exact=True).press("Enter")
    expect(current).to_be_focused()
    for row, issued in ((current, revised), (first, original)):
        download(page, row, ReportVersion.objects.get(pk=issued.pk))

    page.goto(reverse("portal:home"))
    assert count(new_reports) == 0 and not page.console_errors


def test_site_can_search_for_reference_as_displayed(
    page, view, lab, supervisor, accessioner, consultation_args, make_user
):
    references = (REFERENCE, " ".join(REFERENCE.split()), "W" * 60)
    orders = [
        accession_case(actor=accessioner, **consultation_args(submitter_reference=reference))
        for reference in references
    ]
    account = make_user("outside-reference-site", client=orders[0].client)
    set_portal_access(
        actor=supervisor,
        user_id=account.pk,
        expected_client_id=orders[0].client_id,
        sites=[orders[0].site],
    )
    sign_in(page, account.username, PASSWORD)
    cases_link = page.get_by_role("navigation", name="Portal").get_by_role(
        "link", name="Cases", exact=True
    )
    results = page.get_by_role("table", name="Cases", exact=True).locator("tbody tr")

    for reference, order in zip(references, orders, strict=True):
        cases_link.press("Enter")
        expect(results).to_have_count(len(orders))
        check_layout(page, view, "Outside references")
        link = page.get_by_role("link", name=order.number, exact=True)
        row = results.filter(has=link)
        displayed = row.locator("td").nth(2).inner_text()
        if view.phone:
            open_filter_sheet(page)
        search = grid_search(page, "Filter cases")
        search.fill(displayed)
        search.press("Enter")
        expect(results).to_have_count(1)
        assert results.get_by_role("link").inner_text() == order.number, displayed
        assert displayed == reference

        link.press("Enter")
        expect(page.get_by_role("heading", level=1)).to_have_text(order.number)
        fact = page.locator(".vr-facts > div").filter(
            has=page.get_by_text("Your reference", exact=True)
        )
        assert fact.locator("dd").inner_text() == reference
        check_layout(page, view, "Outside reference on case")
    assert not page.console_errors
