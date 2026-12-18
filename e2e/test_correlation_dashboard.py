"""Follow the correlation dashboard count and its priority subset by keyboard."""

import re

import pytest
from django.urls import reverse
from helpers import sign_in
from playwright.sync_api import expect
from test_dashboard import OPEN_CORRELATIONS, figure_count, list_total
from test_phone_layout import PHONES, check

from cases.tests.conftest import *  # noqa: F403 - synthetic accession fixtures
from catalog.models import Priority
from cytology.correlation import record_review
from cytology.correlation_selectors import review
from cytology.tests.conftest import screener as screener
from cytology.tests.correlation_helpers import correlation_cases as correlation_cases
from histology.tests.conftest import he as he
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import PASSWORD
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer

pytestmark = pytest.mark.django_db(transaction=True)
PAGE = "Correlations and look-back reviews"
QUEUE = "cytology:correlation"


def test_correlation_figure_and_priority_link_follow_the_open_pairs(
    page, view, signer, correlation_cases
):
    priority = Priority.objects.create(code="RUSH", name="Rush", position=1)
    trigger = correlation_cases.flagged(priority=priority)
    peer = correlation_cases.surgery(demonstration=True)
    correlation_cases.negative()
    sign_in(page, signer.username, PASSWORD)
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    work = page.get_by_role("region", name="Work", exact=True)
    expect(work.get_by_role("heading", name="Cytology supervision")).to_be_visible()
    count = work.get_by_role("link", name=OPEN_CORRELATIONS)
    expect(count).to_be_visible()
    expect(count).to_contain_text("Oldest signed")
    expect(count).to_contain_text("2 ahead of Routine")
    expect(count).to_contain_text("1 demonstration record")
    assert figure_count(count) == 2
    home = reverse("dashboard")
    queue_url = reverse(QUEUE, query={"queue": "open"})
    ahead_url = reverse(QUEUE, query={"queue": "open", "ahead": "yes"})
    expect(count).to_have_attribute("href", queue_url)
    problems = []
    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Correlation dashboard", problems)

    count.press("Enter")
    expect(page).to_have_url(re.compile(re.escape(queue_url) + "$"))
    expect(page.get_by_role("heading", name=PAGE, level=1)).to_be_visible()
    assert list_total(page) == 2
    expect(page.get_by_text(peer.report.case.number, exact=False).last).to_be_visible()
    expect(page.get_by_text(trigger.report.case.patient.number, exact=True)).to_have_count(0)
    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Correlations and look-back reviews", problems)

    page.goto(home)
    page.get_by_role("button", name="Queue definitions").press("Enter")
    sheet = page.get_by_role("dialog", name="Queue definitions")
    definition = sheet.locator("dl > div").filter(
        has=page.get_by_text(OPEN_CORRELATIONS, exact=True)
    )
    ahead = definition.get_by_role("link", name="2 ahead of Routine")
    expect(ahead).to_have_attribute("href", ahead_url)
    ahead.press("Enter")
    expect(page).to_have_url(re.compile(re.escape(ahead_url) + "$"))
    assert list_total(page) == 2

    record_review(
        actor=signer,
        trigger_id=trigger.pk,
        peer_id=peer.pk,
        evidence=review(signer, trigger.pk, peer.pk).evidence,
        outcome="agreement",
    )
    page.goto(home)
    assert figure_count(count) == 1
    count.press("Enter")
    assert list_total(page) == 1
    assert not problems, problems
    assert not page.console_errors
