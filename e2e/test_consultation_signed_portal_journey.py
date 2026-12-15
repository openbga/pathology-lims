"""A referring site opens the current and earlier signed consultations from Portal Home."""

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_portal_home import count, queue
from test_portal_reports import download

from cases.tests.conftest import *  # noqa: F403 - synthetic accession and account fixtures
from cases.tests.conftest import PASSWORD
from clients.services import set_portal_access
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
