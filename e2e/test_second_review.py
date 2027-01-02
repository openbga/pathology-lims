"""Second review before sign-out, in the browser: the case's pathologist asks a colleague about a
drafted part, the case shows it holds the sign-out, the colleague opens the request from their
dashboard figure and replies with a minor discrepancy, the case's pathologist opens the reply from
theirs and resolves it, and a supervisor finds the reply from the monthly table. On a phone (dark)
and a desktop (light), without sideways scrolling. Synthetic data only."""

import re

import pytest
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_assignment import PASSWORD, accession, check, choice, give, label, pathologist

pytestmark = pytest.mark.django_db(transaction=True)

DESKTOP_WIDE = {"width": 1280, "height": 860}
PHONE = {"width": 390, "height": 844}
LAYOUTS = [
    pytest.param((PHONE, "dark"), id="phone-dark"),
    pytest.param((DESKTOP_WIDE, "light"), id="desktop-light"),
]
QUESTION = "Synthetic question: is the lateral margin involved?"
REPLY = "Synthetic reply: the lateral margin is clear in the levels examined."
NOTE = "Synthetic note: agreed with the reviewer, draft kept."


def drafted(case, person):
    from signout.diagnosis import save_diagnosis

    parts = list(case.parts.order_by("sequence").values_list("pk", flat=True))
    save_diagnosis(actor=person, case_id=case.pk, parts=parts, text="Synthetic benign nevus.")


ASKED, TO_CLOSE = "second_reviews_asked_of_me", "my_second_reviews_to_close"


def figure(page, key, count):
    """The dashboard's figure `key`, once it shows `count`."""
    page.goto("/")
    link = page.locator(f'[data-figure="{key}"]')
    unit = "second review" if count == 1 else "second reviews"
    expect(link.locator(".vr-queue-count")).to_have_text(f"{count} {unit}")
    return link


@pytest.mark.parametrize("layout", LAYOUTS)
def test_ask_reply_and_resolve_a_second_review(page: Page, demo, layout):
    size, theme = layout
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    owner = pathologist("e2e_review_owner")
    colleague = pathologist("e2e_review_colleague")
    case = accession("E2E-SECOND-REVIEW", ready=True)
    give(case, owner)
    drafted(case, owner)
    problems = []

    sign_in(page, owner.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    panel = page.get_by_role("region", name="Second review")
    expect(panel).to_contain_text("No second review is asked.")
    panel.get_by_role("link", name="Ask for a second review").click()
    expect(page.get_by_role("heading", level=1, name="Ask for a second review")).to_be_visible()
    check(page, "Ask for a second review", problems)
    pick(field(page, "Reviewer"), label=choice(colleague))
    page.get_by_label("Part A", exact=True).check()
    field(page, "Question").fill(QUESTION)
    page.get_by_role("button", name="Ask for a second review").click()
    expect(page.get_by_text(f"Second review asked of {label(colleague)}.")).to_be_visible()
    panel = page.get_by_role("region", name="Second review")
    expect(panel).to_contain_text("Waiting for reply")
    expect(panel).to_contain_text(QUESTION)
    expect(
        page.get_by_text(re.compile("Resolve or withdraw each open second review"))
    ).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, colleague.username, PASSWORD)
    figure(page, TO_CLOSE, 0)
    figure(page, ASKED, 1).click()
    expect(page).to_have_url(re.compile("/review/#second-reviews-asked$"))
    asked = page.get_by_role("region", name="Second reviews asked of you")
    expect(asked).to_be_in_viewport()
    expect(asked).to_contain_text(case.number)
    check(page, "Worklist", problems)
    asked.get_by_role("link", name=re.compile(re.escape(case.number))).click()
    expect(page.get_by_role("heading", level=1, name="Reply to a second review")).to_be_visible()
    expect(page.get_by_role("region", name="Drafts to review")).to_contain_text(
        "Synthetic benign nevus."
    )
    check(page, "Reply to a second review", problems)
    answers = page.get_by_role("group", name="Agreement with the draft")
    expect(answers.get_by_role("radio")).to_have_count(4)
    expect(answers.get_by_role("radio", checked=True)).to_have_count(0)
    field(page, "Reply").fill(REPLY)
    answers.get_by_label("Minor discrepancy", exact=True).check()
    page.get_by_role("button", name="Record the reply").click()
    expect(page.get_by_text("Reply recorded.")).to_be_visible()
    figure(page, ASKED, 0)

    page.context.clear_cookies()
    sign_in(page, owner.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    panel = page.get_by_role("region", name="Second review")
    expect(panel).to_contain_text(REPLY)
    expect(panel).to_contain_text("Minor discrepancy")
    figure(page, TO_CLOSE, 1).click()
    expect(page).to_have_url(re.compile("/review/#second-reviews-to-close$"))
    waiting = page.get_by_role("region", name="Second reviews to close")
    expect(waiting).to_be_in_viewport()
    expect(waiting).to_contain_text(f"{label(colleague)} replied at")
    check(page, "Worklist with a second review to close", problems)
    waiting.get_by_role("link", name=re.compile(re.escape(case.number))).click()
    expect(
        page.get_by_role("heading", level=1, name="Resolve or withdraw a second review")
    ).to_be_visible()
    expect(page.locator("main")).to_contain_text("Minor discrepancy")
    check(page, "Resolve or withdraw", problems)
    page.get_by_label("Resolved", exact=True).check()
    field(page, "Note").fill(NOTE)
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Second review resolved.")).to_be_visible()
    panel = page.get_by_role("region", name="Second review")
    expect(panel).to_contain_text("Resolved")
    expect(panel).to_contain_text(NOTE)
    expect(
        page.get_by_text(re.compile("Resolve or withdraw each open second review"))
    ).to_have_count(0)
    check(page, "Case review", problems)
    # At 0 the figure opens the worklist itself, which then has no panel.
    figure(page, TO_CLOSE, 0).click()
    expect(page).to_have_url(re.compile("/review/$"))
    expect(page.get_by_role("region", name="Second reviews to close")).to_have_count(0)

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    page.goto("/quality-indicators/")
    table = page.get_by_role("table", name="Second review agreement", exact=True)
    expect(table.get_by_role("columnheader", name="Share in agreement")).to_be_attached()
    month = table.get_by_role("row").nth(1)
    expect(month).to_contain_text("0.0%")
    check(page, "Quality indicators", problems)
    link = month.get_by_role("link", name=re.compile("^1 · Minor · "))
    link.focus()
    page.keyboard.press("Enter")
    expect(
        page.get_by_role("heading", level=1, name="Second reviews with a minor discrepancy")
    ).to_be_visible()
    found = page.get_by_role("row").filter(has_text=case.number)
    expect(found).to_contain_text("Request 1 · Part A")
    expect(found).to_contain_text("Minor discrepancy")
    expect(page.locator("main")).not_to_contain_text(REPLY)
    check(page, "Second reviews with a minor discrepancy", problems)
    found.get_by_role("link", name=case.number).click()
    expect(page).to_have_url(re.compile(f"/review/cases/{case.pk}/#second-review$"))
    panel = page.get_by_role("region", name="Second review")
    expect(panel).to_be_in_viewport()
    expect(panel).to_contain_text(REPLY)
    assert problems == []
    assert page.console_errors == []
