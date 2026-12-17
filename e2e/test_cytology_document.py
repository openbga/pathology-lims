"""Read a signed cytology review and its amendment with demonstration accounts."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect
from test_cytology_grossing import fresh_part
from test_further_addendum import help_for
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import download
from test_report_addenda import check_layout
from test_sign_out import header

from accounts.models import User
from catalog.selectors import default_stain
from core import signoffs
from cytology.tests.screen_helpers import block, details, direct, screen
from histology.tests.test_staining_services import cut, done
from reports.models import ReportVersion
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_cytology_release import FIRST, NOTE, REASON, diagnose

pytestmark = pytest.mark.django_db(transaction=True)


def test_read_the_original_preparation_review_and_corrected_adequacy(page, demo, sign_in_as, view):
    part = fresh_part()
    case = part.case
    screener = User.objects.get(username="demo_cytotechnologist")
    bench = User.objects.get(username="demo_histotechnologist")
    signer = User.objects.get(username="demo_pathologist")
    details(screener, part, FIRST)
    slide = direct(screener, part, default_stain(), "liquid_based")
    slides = cut(bench, case, block(screener, part), count=2)
    done(bench, case, slide, *slides)
    for code in ("A-1", "A1"):
        screen(screener, case, code, notes=NOTE)
    diagnose(case, signer, User.objects.get(username="demo_supervisor"))
    first = sign(signer, case, password=demo.password)
    updated = "Updated demonstration.\n" + "Ж" * 200 + "\nFinal line."
    second = amendment(
        signer, case, first, password=demo.password, values=[("adequacy:A", updated)], reason=REASON
    )
    sign_in_as("pathologist")
    main = page.get_by_role("main")
    panel = main.get_by_role("region", name="Cytology preparations", exact=True)
    for issue, value in ((first, FIRST), (second, updated)):
        page.goto(reverse("reports:version", args=[issue.number]))
        expect(panel.get_by_role("heading", name="Original review")).to_be_visible()
        expect(panel).to_contain_text(first.number)
        expect(panel).to_contain_text(signoffs.name_of(signer))
        expect(panel).to_contain_text("A. Example source")
        expect(panel).to_contain_text("A-1 · Liquid-based preparation")
        expect(panel).to_contain_text("A1 · Cell block")
        expect(panel).to_contain_text("A1-1, A1-2")
        assert value in panel.inner_text()
        expect(panel.get_by_text("Corrected in", exact=True)).to_have_count(int(issue == second))
        if issue == second:
            expect(panel).to_contain_text(second.number)
            expect(panel).not_to_contain_text(FIRST)
        expect(main).not_to_contain_text(NOTE)
        expect(main.get_by_role("heading", name="Gross description")).to_have_count(0)
        action = header(page).get_by_role("link", name="Download PDF")
        check_layout(page, view, "Issued cytology report", primary=action)
        assert_focus_ring(action)
        download(page, header(page), ReportVersion.objects.get(pk=issue.pk))
    help_for(page, "reports-version", "Cytology preparations")
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    expect(main).to_contain_text("Report hidden after leaving the page.")
    expect(panel).to_have_count(0)
    assert updated not in page.content()
    assert not page.console_errors
