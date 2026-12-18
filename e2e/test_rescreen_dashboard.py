"""Follow each rescreening dashboard figure in both layouts and themes."""

import re

import pytest
from django.urls import reverse
from helpers import grid_search, sign_in
from playwright.sync_api import expect
from test_dashboard import CHANGED_RESCREENS, WAITING_RESCREENS, figure_count, list_total
from test_phone_layout import PHONES, check, filter_button

from accounts.models import User
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cases.seed import demo_cases
from core.models import AccessRecord
from cytology.tests.rescreen_helpers import decide, rescreen

pytestmark = pytest.mark.django_db(transaction=True)

EXAMPLES = {"waiting": "DEMO-REQ-023", "changed": "DEMO-REQ-024"}


def test_waiting_and_changed_figures_lead_to_current_work(page, demo, view):
    examples = demo_cases(EXAMPLES.values())
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])

    for role, queue, label, oldest, time_label in (
        ("supervisor", "waiting", WAITING_RESCREENS, "selected", "Selected"),
        ("pathologist", "changed", CHANGED_RESCREENS, "rescreened", "Rescreened"),
    ):
        case = examples[EXAMPLES[queue]]
        username = f"demo_{role}"
        account = User.objects.get(username=username)
        page.context.clear_cookies()
        sign_in(page, username, demo.password)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        figure = page.get_by_role("region", name="Work", exact=True).get_by_role("link", name=label)
        expect(figure).to_be_visible()
        expect(figure).to_contain_text(f"Oldest {oldest}")
        expect(figure).to_contain_text("1 demonstration record")
        assert figure_count(figure) == 1
        if queue == "waiting":
            rolling = page.get_by_role("link", name="My slides in the current 24 hours")
            expect(rolling).to_contain_text("Limit 48 slides (demonstration)")
            assert figure_count(rolling) == 2
        queue_url = reverse("cytology:rescreening", query={"queue": queue})
        expect(figure).to_have_attribute("href", queue_url)
        figure.press("Enter")
        expect(page.get_by_role("heading", level=1, name="Rescreening")).to_be_visible()
        expect(
            page.get_by_role("navigation", name="Rescreening queues").get_by_role(
                "link", name=queue.capitalize()
            )
        ).to_have_attribute("aria-current", "page")
        assert list_total(page) == 1
        table = page.get_by_role("table", name="Rescreening")
        row = table.get_by_role("rowheader", name=case.number)
        expect(row).to_contain_text("(demonstration)")
        expect(table.locator("td time")).to_have_count(1)
        if view.phone:
            for size in PHONES:
                page.set_viewport_size(size)
                check(page, f"{time_label} rescreening list", problems)
            toggle = filter_button(page)
            toggle.press("Enter")
            filters = page.get_by_role("dialog", name="Filter and sort")
            expect(filters).to_be_visible()
            expect(filters.get_by_role("link", name=time_label)).to_be_visible()
            page.keyboard.press("Escape")
            expect(toggle).to_be_focused()
            toggle.press("Enter")
        else:
            expect(table.get_by_role("columnheader", name=time_label)).to_be_visible()
        search = grid_search(page, "Filter the rescreening queue")
        search.fill(case.number.lower())
        search.press("Enter")
        expect(page).to_have_url(re.compile(rf"[?&]queue={queue}(?:&|$)"))
        assert list_total(page) == 1
        detail_url = reverse("cytology:rescreen", args=[case.pk])
        link = row.get_by_role("link", name=case.number)
        expect(link).to_have_attribute("href", detail_url)
        reads = AccessRecord.objects.filter(
            account=account,
            kind=AccessRecord.Kind.RECORD,
            object_type="cases.case",
            object_id=str(case.pk),
            patient_at_read_id=case.patient_id,
        )
        before = reads.count()
        link.press("Enter")
        expect(page).to_have_url(re.compile(re.escape(detail_url) + "$"))
        assert reads.count() == before + 1

        if queue == "waiting":
            rescreen(account, case)
        else:
            decide(account, case)
        page.goto(reverse("dashboard"))
        expect(figure).to_be_visible()
        assert figure_count(figure) == 0
        figure.press("Enter")
        assert list_total(page) == 0
        expect(page.get_by_role("link", name=case.number, exact=True)).to_have_count(0)
        if queue == "waiting":
            account.user_permissions.remove(
                account.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
            )
            assert page.request.get(queue_url).status == 403
    assert not problems, problems
    assert not page.console_errors
