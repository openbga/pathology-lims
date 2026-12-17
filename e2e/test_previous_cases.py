"""Approve an earlier synthetic report and review, link and withdraw it while drafting."""

import re

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import check, draft, give
from test_sign_out import header, sign_button

from accounts.models import User
from cases.seed import demo_cases
from core.models import AccessKind, AccessRecord
from signout.models import PreviousCaseRelation

pytestmark = pytest.mark.django_db(transaction=True)
SIGNED = "Synthetic diagnosis for the earlier case."
UNSAVED = "Synthetic wording for the current case, still being typed."
REASON = "Review the earlier synthetic specimen alongside this case."


def _popup(page, control, view):
    control.focus()
    with page.expect_popup() as opened:
        page.keyboard.press("Enter")
    popup = opened.value
    popup.set_viewport_size(view.viewport)
    popup.emulate_media(color_scheme=view.theme)
    return popup


def _forget(page, event):
    page.evaluate(
        "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted: true}))", event
    )


def test_previous_cases_keep_the_active_draft_and_clear_private_content_on_navigation(
    page: Page,
    demo,
    view,
):
    cases = demo_cases(["DEMO-REQ-016", "DEMO-REQ-001"])
    earlier, current = cases["DEMO-REQ-016"], cases["DEMO-REQ-001"]
    actor = User.objects.get(username="demo_pathologist")
    give(earlier, actor)
    give(current, actor)
    draft(earlier, actor, "A", SIGNED, microscopic="Synthetic earlier microscopic narrative.")

    sign_in(page, actor.username, demo.password)
    page.goto(reverse("signout:case", args=[earlier.pk]))
    header(page).get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    sign_button(page).click()
    number = f"{earlier.number}-R1"
    expect(page.get_by_role("heading", level=1, name=number)).to_be_visible()

    page.goto(reverse("signout:case", args=[current.pk]))
    page.get_by_role("link", name="Add a diagnosis", exact=True).click()
    editor = page.get_by_role("dialog")
    diagnosis = field(editor, "Diagnosis")
    diagnosis.fill(UNSAVED)
    history = editor.get_by_role("region", name="Previous cases")
    expect(history).to_contain_text(SIGNED)
    expect(history).not_to_contain_text("Synthetic earlier microscopic narrative.")
    earlier_link = history.get_by_role("link", name=re.compile(rf"^{re.escape(earlier.number)}"))
    if view.phone:
        earlier_link.scroll_into_view_if_needed()
        assert earlier_link.bounding_box()["height"] >= 44
    problems = []
    check(page, "Diagnosis editor with previous cases", problems)

    prior_page = _popup(page, earlier_link, view)
    expect(prior_page.get_by_role("region", name="Report versions")).to_contain_text(number)
    prior_page.close()
    expect(diagnosis).to_have_value(UNSAVED)
    assert (
        AccessRecord.objects.filter(
            account=actor,
            object_type="cases.case",
            kind=AccessKind.RECORD,
            object_id=str(earlier.pk),
            patient_at_read_id=earlier.patient_id,
        ).count()
        >= 2
    )

    link = history.get_by_role("link", name=re.compile(r"^Link previous case"))
    link_page = _popup(page, link, view)
    expect(link_page.get_by_role("heading", level=1, name="Link previous case")).to_be_visible()
    check(link_page, "Previous-case link form", problems)
    field(link_page, "Reason").fill(REASON)
    link_page.get_by_role("button", name="Save link", exact=True).click()
    expect(link_page.get_by_role("region", name="Link history")).to_contain_text(REASON)
    expect(diagnosis).to_have_value(UNSAVED)

    for event in ("pagehide", "pageshow"):
        link_page.reload()
        expect(link_page.get_by_role("region", name="Link history")).to_contain_text(REASON)
        reason = field(link_page, "Reason")
        reason.fill("Unsaved private example.")
        _forget(link_page, event)
        expect(
            link_page.get_by_text("Link history hidden after leaving the page.", exact=False)
        ).to_be_visible()
        assert "Unsaved private example." not in link_page.content()
        assert REASON not in link_page.content()

    link_page.reload()
    field(link_page, "Reason").fill("The earlier example was linked in error.")
    link_page.get_by_role("button", name="Withdraw link", exact=True).click()
    expect(link_page.get_by_role("region", name="Link history")).to_contain_text("Withdrawn")
    link_page.close()
    assert list(PreviousCaseRelation.objects.order_by("pk").values_list("action", flat=True)) == [
        "link",
        "withdraw",
    ]
    expect(diagnosis).to_have_value(UNSAVED)

    review = page.context.new_page()
    review.set_viewport_size(view.viewport)
    review.emulate_media(color_scheme=view.theme)
    review.goto(reverse("signout:case", args=[current.pk]))
    archived = review.get_by_role("region", name="Previous-case link history")
    withdrawn = archived.locator("summary").filter(has_text="Withdrawn")
    withdrawn.focus()
    review.keyboard.press("Enter")
    expect(archived.get_by_text(REASON, exact=True)).to_be_visible()
    check(review, "Case review with link history", problems)
    _forget(review, "pageshow")
    expect(archived).to_contain_text("Previous-case link history hidden after leaving the page.")
    assert REASON not in review.content()
    review.close()

    _forget(page, "pagehide")
    expect(history).to_contain_text("Signed findings hidden after leaving the page.")
    expect(history).not_to_contain_text(SIGNED)
    expect(diagnosis).to_have_value(UNSAVED)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("handover", [False, True], ids=["still-assigned", "reassigned"])
def test_a_case_move_replaces_the_open_editor_with_a_fresh_review_link(page: Page, demo, handover):
    from test_diagnosis import part_box, pathologist

    from emergency.tests.test_case_moves_and_cancellations import move
    from signout.models import Assignment
    from signout.services import assign_case

    cases = demo_cases(["DEMO-REQ-001", "DEMO-REQ-003", "DEMO-REQ-016"])
    current, other, prior = (
        cases[reference] for reference in ("DEMO-REQ-001", "DEMO-REQ-003", "DEMO-REQ-016")
    )
    actor = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    give(current, actor)
    sign_in(page, actor.username, demo.password)
    page.goto(reverse("signout:case", args=[current.pk]))
    page.get_by_role("link", name="Add a diagnosis", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("region", name="Previous cases")).to_contain_text(prior.number)
    part_box(dialog, "A").check()
    field(dialog, "Diagnosis").fill(UNSAVED)
    move(supervisor, current.pk, other.patient)
    if handover:
        assignment = Assignment.objects.get(case_id=current.pk)
        colleague = pathologist("previous_case_handover")
        assign_case(
            actor=supervisor,
            case_id=current.pk,
            pathologist=colleague.pk,
            seen=assignment.pk,
            reason="Synthetic handover after correction.",
        )
    dialog.get_by_role("button", name="Save the diagnosis", exact=True).click()
    expect(dialog.get_by_text("Nothing was saved", exact=True)).to_be_visible()
    expect(field(dialog, "Diagnosis")).to_have_count(0)
    expect(dialog).not_to_contain_text(prior.number)
    assert UNSAVED not in dialog.inner_text()
    if handover:
        dialog.get_by_role("link", name="Open the case", exact=True).click()
        expect(dialog).to_have_count(0)
        expect(page.get_by_role("link", name="Add a diagnosis", exact=True)).to_have_count(0)
    else:
        dialog.get_by_role("link", name="Reopen the diagnosis editor").click()
        expect(field(dialog, "Diagnosis")).to_have_value("")
        expect(dialog.get_by_role("region", name="Previous cases")).not_to_contain_text(
            prior.number
        )
