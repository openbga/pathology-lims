"""Stain and check demonstration slides, check one by its identifier as a barcode scanner types
it, reject a slide and cut it again, and send a case that is ready for review back to histology
and mark it ready again."""

import re

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_stain_check_reject_and_cut_again(page, demo, view):
    from cases.models import Case

    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    problems = []
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/histology/staining/")
    expect(page.get_by_role("heading", level=1, name="Staining and checking")).to_be_visible()
    # The seed stained A1-1 and A1-2 and checked A1-1; the third case is ready for review.
    ready = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-003")
    expect(page.get_by_role("link", name=ready.number, exact=True)).to_have_count(0)
    if view.phone:
        check(page, "Staining and checking queue", problems)
    page.get_by_role("link", name=case.number, exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=f"Staining and checking · {case.number}")
    ).to_be_visible()
    expect(page.get_by_text("1 of 2 slides checked")).to_be_visible()
    if view.phone:
        check(page, "Staining and checking page", problems)

    # A scanner types the label and presses Enter; the field is ready for the next slide.
    scan = field(page, "Slide identifier")
    scan.fill(f"{case.number.lower()}-a1-2")
    scan.press("Enter")
    expect(page.get_by_text("Slide A1-2 recorded checked.")).to_be_visible()
    expect(field(page, "Slide identifier")).to_be_focused()
    expect(page.get_by_text("2 of 2 slides checked")).to_be_visible()

    # A slide of another case is refused, nothing saved.
    other = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-003")
    field(page, "Slide identifier").fill(f"{other.number}-A1-2")
    field(page, "Slide identifier").press("Enter")
    expect(page.get_by_text(re.compile(r"is not a slide of this case"))).to_be_visible()

    # Reject A1-1 to cut it again; its block returns to the microtomy queue.
    page.get_by_role("link", name="Reject slide A1-1").click()
    field(page, "Reason for rejecting").fill("Demonstration reason: torn section.")
    if view.phone:
        check(page, "Reject slide", problems)
    page.get_by_role("button", name="Reject slide", exact=True).click()
    expect(page.get_by_text("Slide A1-1 rejected, to cut again.")).to_be_visible()
    slides = page.get_by_role("region", name=re.compile(r"^Slides"))
    expect(slides.get_by_text("Rejected, to cut again")).to_be_visible()
    page.goto("/histology/microtomy/")
    expect(page.get_by_role("link", name=f"{case.number}-A1", exact=True)).to_be_visible()

    # Cut it again with the rejected slide's stain; the new slide waits to be stained.
    page.goto(f"/histology/cases/{case.pk}/staining/")
    page.get_by_role("link", name="Cut again slide A1-1").click()
    expect(field(page, "Stain")).to_be_visible()
    if view.phone:
        check(page, "Cut slide again", problems)
    page.get_by_role("button", name="Record the slide", exact=True).click()
    expect(page.get_by_text("Slide A1-1 cut again as A1-3.")).to_be_visible()
    slides = page.get_by_role("region", name=re.compile(r"^Slides"))
    expect(slides.get_by_text("Rejected, cut again as A1-3")).to_be_visible()

    # Stain it by ticking its row.
    to_stain = page.get_by_role("region", name=re.compile(r"^To stain"))
    to_stain.get_by_role("checkbox", name="Select slide A1-3").check()
    to_stain.get_by_role("button", name="Record stained").click()
    expect(page.get_by_text("1 slide recorded stained: A1-3.")).to_be_visible()
    assert not problems, problems


def test_send_a_ready_case_back_and_mark_it_ready_again(page, demo, view):
    from cases.models import Case

    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-003")
    problems = []
    sign_in(page, "demo_pathologist", demo.password)
    # A pathologist finds the ready case from Cases, and its histology pages from its page.
    page.goto("/cases/")
    page.get_by_role("link", name=case.number, exact=True).click()
    page.get_by_role("link", name="Staining and checking", exact=True).click()
    expect(page.get_by_text("Every expected slide of this case is checked.")).to_be_visible()
    page.get_by_role("link", name="Send back to histology").click()
    field(page, "Reason for sending it back").fill("Demonstration reason: slide label smudged.")
    if view.phone:
        check(page, "Send back to histology", problems)
    page.get_by_role("button", name="Send back to histology", exact=True).click()
    sent = f"{case.number} (demonstration) sent back to histology."
    expect(page.get_by_text(sent)).to_be_visible()
    reason = page.get_by_text(re.compile(r"Demonstration reason: slide label smudged"))
    expect(reason).to_have_count(2)  # the notice and the list of times it was sent back
    page.context.clear_cookies()  # the next person at the bench

    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/histology/staining/")
    expect(page.get_by_role("link", name=case.number, exact=True)).to_be_visible()
    page.get_by_role("link", name=case.number, exact=True).click()
    page.get_by_role("button", name="Mark ready again").click()
    expect(page.get_by_text("The case is ready for review again.")).to_be_visible()
    expect(page.get_by_text("Every expected slide of this case is checked.")).to_be_visible()
    if view.phone:
        check(page, "Ready again", problems)
    assert not problems, problems
