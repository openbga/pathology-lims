"""Direct preparations can be checked before grossing and returned before screening."""

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_cytology_grossing import check_help, fresh_part
from test_phone_layout import PHONES, check

from accounts.models import User
from catalog.selectors import default_stain
from cytology.tests.screen_helpers import details, direct, screen
from histology.checking import histology_work, send_back
from histology.models import Grossing

pytestmark = pytest.mark.django_db(transaction=True)


def test_ungrossed_slide_and_resolution_before_fresh_screening(page, sign_in_as, view):
    sign_in_as("histotechnologist")
    part = fresh_part()
    case = part.case
    screener = User.objects.get(username="demo_cytotechnologist")
    problems = []
    if view.phone:
        page.set_viewport_size(PHONES[0])

    page.goto(reverse("histology:queue", query={"q": case.number}))
    expect(page.get_by_text("No matching cases", exact=True)).to_be_visible()
    check_help(page, "Cases on the non-gynecologic cytology workflow skip this queue")
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Slides", exact=True).press("Enter")
    expect(page.get_by_text("No blocks or slides recorded.")).to_be_visible()
    check_help(page, "you can open Slides before grossing")
    if view.phone:
        check(page, "Slides before grossing", problems)

    page.get_by_role("main").get_by_role("link", name="Staining and checking", exact=True).press(
        "Enter"
    )
    expect(page.get_by_text("Part A needs a direct preparation or cell block")).to_be_visible()
    details(screener, part, "Example part observation.")
    direct(screener, part, default_stain())
    page.reload()
    expect(page.get_by_text("Screening pending", exact=True)).to_be_visible()
    page.get_by_role("checkbox", name="Select slide A-1").check()
    page.get_by_role("button", name="Record stained").press("Enter")
    expect(page.get_by_text("1 slide recorded stained: A-1.")).to_be_visible()
    scan = field(page, "Slide identifier")
    scan.fill("A-1")
    scan.press("Enter")
    expect(scan).to_be_focused()
    expect(page.get_by_text("1 of 1 slide checked")).to_be_visible()
    expect(page.get_by_text("Screening pending", exact=True)).to_be_visible()
    check_help(page, "You can resolve a send-back before screening.")

    screen(screener, case, notes="Example internal note.")
    page.reload()
    expect(page.get_by_text("Every active preparation has a current screening.")).to_be_visible()
    send_back(
        actor=User.objects.get(username="demo_pathologist"),
        case_id=case.pk,
        seen_handoffs=0,
        seen_work=histology_work(case.pk),
        reason="Check the preparation label.",
    )
    screen(screener, case, action="void", reason="Recorded in error.")
    page.reload()
    expect(page.get_by_text("The case still needs screening before review.")).to_be_visible()
    resolve = page.get_by_role("button", name="Mark ready again")
    expect(resolve).to_be_visible()
    if view.phone:
        for size in PHONES:
            page.set_viewport_size(size)
            check(page, "Send-back with screening pending", problems)
            expect(resolve).to_have_css("position", "fixed")
            assert resolve.bounding_box()["y"] >= size["height"] - 64
    resolve.press("Enter")
    expect(page.get_by_text("The send-back was resolved.")).to_be_visible()
    expect(page.get_by_text("Screening pending", exact=True)).to_be_visible()
    expect(resolve).to_have_count(0)
    screen(screener, case, reason="Reviewed again.")
    page.reload()
    expect(page.get_by_text("Every active preparation has a current screening.")).to_be_visible()
    for private in ("Example internal note.", "Example part observation."):
        expect(page.get_by_text(private)).to_have_count(0)
    assert not Grossing.objects.filter(part=part).exists()
    assert not problems, problems
    assert not page.console_errors
