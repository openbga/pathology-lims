"""Record ordinary and follow-up marker results using the synthetic demonstration."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id
from test_keyboard_focus import assert_focus_ring

pytestmark = pytest.mark.django_db(transaction=True)

MARKER_RESULT_DIALOGS = {"signout:marker-slide", "signout:marker-completion"}
RESULT = "Synthetic marker example."
CORRECTION = "Synthetic marker correction."
WHY = "Synthetic correction reason."
WITHDRAWAL = "Synthetic withdrawal reason."


@pytest.fixture
def marked_case(demo):
    from accounts.models import User
    from cases.seed import demo_cases
    from catalog.services import create_marker_choice, create_stain
    from histology.models import Slide
    from reports.tests.test_marker_issuance import ordinary

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    supervisor = User.objects.get(username="demo_supervisor")
    bench = User.objects.get(username="demo_histotechnologist")
    actor = User.objects.get(username="demo_pathologist")
    stain = create_stain(actor=supervisor, code="E2E-MARKER", name="Example marker", kind="ihc")
    create_marker_choice(actor=supervisor, code="E2E-CHOICE", name="Example result choice")
    source = Slide.objects.filter(part__case=case, checked_at__isnull=False).first()
    return case, ordinary(bench, case, source, stain), stain, actor, bench


def ends_at(page, path):
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))


def no_overflow(page, view, control):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    if view.phone:
        assert control.bounding_box()["height"] >= 44


def test_an_ordinary_result_has_exact_values_and_history_in_both_themes(
    page: Page, view: View, sign_in_as, marked_case
):
    case, _, _, _, _ = marked_case
    review = reverse("signout:case", args=[case.pk])
    sign_in_as("pathologist")
    page.goto(review)
    main = page.get_by_role("main")
    markers = main.get_by_role("region", name="Marker results", exact=True)
    opener = markers.get_by_role("link", name=re.compile("^Record marker result for"))
    expect(markers).to_contain_text("No result recorded")
    no_overflow(page, view, opener)
    assert_focus_ring(opener)
    opener.press("Enter")
    dialog = page.get_by_role("dialog", name="Record marker result", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator(":focus")).to_be_visible()
    assert dialog.locator("[data-vr-kept]").count() == 0
    submit = dialog.get_by_role("button", name="Save marker result", exact=True)
    no_overflow(page, view, submit)
    dialog.get_by_role("button", name="Help", exact=True).press("Enter")
    expect(page.locator("#vr-documentation")).to_be_visible()
    assert help_id(page) == "signout-marker-slide"
    page.get_by_role("button", name="Close documentation", exact=True).press("Enter")
    expect(page.locator("#vr-documentation")).to_be_hidden()

    field(dialog, "Result text").fill(RESULT)
    field(dialog, "Intensity unit").fill("example units")
    submit.press("Enter")
    expect(field(dialog, "Intensity unit")).to_be_focused()
    expect(field(dialog, "Result text")).to_have_value(RESULT)
    expect(dialog).to_contain_text("Enter a value for this unit.")
    pick(field(dialog, "Result from list"), label="Example result choice (E2E-CHOICE, revision 1)")
    field(dialog, "Intensity").fill("+0.00")
    field(dialog, "Proportion").fill("-000.000")
    submit.press("Enter")
    expect(dialog).to_be_hidden()
    ends_at(page, review)
    expect(markers).to_contain_text("+0.00 example units")
    expect(markers).to_contain_text("-000.000")
    expect(markers).to_contain_text("Example result choice")

    correct = markers.get_by_role("link", name=re.compile("^Correct marker result for"))
    correct.press("Enter")
    dialog = page.get_by_role("dialog", name="Correct marker result", exact=True)
    expect(field(dialog, "Intensity")).to_have_value("+0.00")
    field(dialog, "Result text").fill(CORRECTION)
    field(dialog, "Reason").fill(WHY)
    dialog.get_by_role("button", name="Save marker result", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    history = markers.locator("details summary")
    history.press("Enter")
    expect(markers.get_by_text(WHY, exact=True)).to_be_visible()
    expect(markers.get_by_text(RESULT, exact=True)).to_be_visible()
    no_overflow(page, view, history)

    preview = reverse("signout:preview", args=[case.pk])
    page.goto(preview)
    expect(markers).to_contain_text(CORRECTION)
    expect(markers).not_to_contain_text(RESULT)
    page.goto(review)
    correct.press("Enter")
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    dialog.get_by_role("link", name="Withdraw marker result", exact=True).press("Enter")
    withdrawing = page.get_by_role("dialog", name="Withdraw marker result", exact=True)
    expect(withdrawing).to_be_visible()
    expect(withdrawing).to_contain_text(CORRECTION)
    field(withdrawing, "Reason").fill(WITHDRAWAL)
    withdrawing.get_by_role("button", name="Withdraw result", exact=True).press("Enter")
    expect(withdrawing).to_be_hidden()
    expect(markers.get_by_text("Result withdrawn", exact=True).first).to_be_visible()
    history.press("Enter")
    expect(markers.get_by_text(WITHDRAWAL, exact=True)).to_be_visible()
    page.goto(preview)
    expect(markers).to_have_count(0)


def test_an_ordinary_editor_without_javascript(browser, live_server, demo, marked_case):
    from signout.models import MarkerResultRevision

    case, slide, _, actor, _ = marked_case
    context = browser.new_context(base_url=live_server.url, java_script_enabled=False)
    try:
        no_script = context.new_page()
        sign_in(no_script, actor.username, demo.password)
        url = reverse("signout:marker-slide", args=[case.pk, slide.pk])
        no_script.goto(url)
        expect(
            no_script.get_by_role("heading", name="Record marker result", level=1)
        ).to_be_visible()
        expect(no_script.get_by_role("dialog")).to_have_count(0)
        field(no_script, "Result text").fill(RESULT)
        no_script.get_by_role("button", name="Save marker result", exact=True).press("Enter")
        ends_at(no_script, reverse("signout:case", args=[case.pk]))
        assert MarkerResultRevision.objects.get(slide=slide).narrative == RESULT
    finally:
        context.close()


def test_a_signed_completion_editor_returns_to_its_addendum(
    page: Page, sign_in_as, demo, marked_case
):
    from reports.tests.conftest import sign
    from reports.tests.test_marker_issuance import completed
    from signout.models import MarkerResultRevision

    case, _, stain, actor, bench = marked_case
    target = sign(actor, case, password=demo.password)
    completion = completed(actor, bench, case, target, stain)
    editor = reverse("signout:marker-completion", args=[case.pk, completion.pk])
    destination = reverse(
        "reports:add_addendum", args=[target.number], query={"completion": completion.pk}
    )
    sign_in_as("pathologist")
    page.goto(editor)
    dialog = page.get_by_role("dialog", name="Record marker result", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(completion.output)
    expect(dialog).to_contain_text(target.number)
    expect(dialog.get_by_role("link", name="Cancel", exact=True)).to_have_attribute(
        "href", re.compile(re.escape(destination) + r"$")
    )
    field(dialog, "Result text").fill(RESULT)
    dialog.get_by_role("button", name="Save marker result", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    ends_at(page, destination)
    marker = MarkerResultRevision.objects.get(completion_id=completion.pk)
    assert marker.slide_id is None and marker.target_id == target.pk and marker.narrative == RESULT


@pytest.mark.parametrize("event", ["pagehide", "pageshow"])
def test_marker_editor_and_result_pages_clear_private_content(
    page: Page, sign_in_as, marked_case, event
):
    from accounts.models import User
    from cases.tests.issued import cancel_case
    from reports.tests.test_marker_issuance import record

    case, slide, _, actor, _ = marked_case
    record(actor, case, slide_id=slide.pk, narrative=RESULT, intensity="+0.00")
    record(actor, case, slide_id=slide.pk, narrative=CORRECTION, reason=WHY)
    editor = reverse("signout:marker-slide", args=[case.pk, slide.pk])
    review = reverse("signout:case", args=[case.pk])
    sign_in_as("pathologist")
    typed = "Synthetic unsaved marker text."
    unsaved_reason = "Synthetic unsaved marker reason."
    hidden = "Marker results hidden after leaving the page."

    def forget():
        page.evaluate(
            "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted: true}))",
            event,
        )
        body = page.content()
        for private in (RESULT, CORRECTION, WHY, typed, unsaved_reason):
            assert private not in body

    for address in (editor, review):
        page.goto(address)
        if address == review:
            marker_panel = page.get_by_role("region", name="Marker results", exact=True)
            expect(marker_panel).to_contain_text(CORRECTION)
            marker_panel.get_by_role("link", name=re.compile("^Correct marker result for")).click()
        dialog = page.get_by_role("dialog", name="Correct marker result", exact=True)
        expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
        expect(field(dialog, "Result text")).to_have_value(CORRECTION)
        dialog.locator("details summary").press("Enter")
        expect(dialog.get_by_text(RESULT, exact=True)).to_be_visible()
        expect(dialog.get_by_text(WHY, exact=True)).to_be_visible()
        field(dialog, "Result text").fill(typed)
        field(dialog, "Reason").fill(unsaved_reason)
        forget()
        expect(dialog).to_contain_text("Marker editor cleared after leaving the page.")
        expect(dialog.locator("form, input, textarea")).to_have_count(0)
        ends_at(page, address)
        dialog.get_by_role("button", name="Close form", exact=True).click()
        page.locator("#vr-form-discard").get_by_role("button", name="Discard changes").click()
        expect(dialog).to_be_hidden()
        if address == review:
            expect(page.get_by_text(re.compile(f"^{re.escape(hidden)}"))).to_be_visible()

    page.goto(reverse("signout:preview", args=[case.pk]))
    expect(page.get_by_role("region", name="Marker results", exact=True)).to_contain_text(
        CORRECTION
    )
    forget()
    expect(page.get_by_text(re.compile(f"^{re.escape(hidden)}"))).to_be_visible()

    cancel_case(
        actor=User.objects.get(username="demo_client_services"),
        case_id=case.pk,
        reason="Synthetic cancellation for the marker history check.",
    )
    page.goto(reverse("cases:detail", args=[case.pk]))
    marker_panel = page.get_by_role("region", name="Marker results", exact=True)
    marker_panel.locator("details summary").press("Enter")
    expect(marker_panel.get_by_text(WHY, exact=True)).to_be_visible()
    forget()
    expect(page.get_by_text(re.compile(f"^{re.escape(hidden)}"))).to_be_visible()
