"""A requisition hold and a part rejection follow the case from the bench to sign-out."""

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_diagnosis import GROSS, give, switch_to, two_part_case
from test_documentation import help_article, open_help
from test_phone_layout import check

from accounts.models import User
from cases.seed import demo_cases
from catalog.models import Stain
from catalog.services import create_reason, create_stain
from custody.models import Location
from custody.tests.helpers import move, scope
from histology.checking import send_back
from histology.microtomy import prepare_from_part
from labels.models import LabelIssue
from processing.selectors import available, workspace
from processing.tests.helpers import start
from requisitions.tests.helpers import decided, raised
from stain_runs import selectors as stain_runs
from stain_runs.tests.helpers import start as start_stain_run

pytestmark = pytest.mark.django_db(transaction=True)


def test_custody_of_a_direct_slide_during_a_hold_and_after_rejection(page, sign_in_as, view):
    sign_in_as("supervisor")
    actor = User.objects.get(username="demo_supervisor")
    case = two_part_case("E2E-CUSTODY-REJECTION")
    first, second = case.parts.order_by("sequence")
    [slide] = prepare_from_part(
        actor=actor,
        case_id=case.pk,
        part_id=first.pk,
        first=1,
        count=1,
        kind="touch",
        stain=Stain.objects.get(code="HE").pk,
    )
    reason = create_reason(actor=actor, code="E2E-CUST", name="Synthetic container mismatch")
    issue = raised(actor, case, reason, first)
    place = Location.objects.get(code="DEMO-CABINET")
    event = move(actor, case, slide, place)
    item = scope(case, slide)
    page.goto(reverse("custody:history", kwargs=item))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    record = page.get_by_role("link", name="Record handling", exact=True)
    correct = page.get_by_role("link", name="Correct handling", exact=True)
    expect(record).to_be_visible()
    expect(correct).to_be_visible()
    open_help(page)
    expect(help_article(page)).to_contain_text("You can record handling during a requisition hold.")
    page.get_by_role("button", name="Close documentation", exact=True).click()

    decided(actor, issue, "reject", reviewed_material=True)
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name=f"Custody history for {case.number}-A-1", exact=True).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("Part rejected")
    expect(main).to_contain_text("Handling cannot be recorded for this item.")
    expect(page.get_by_role("region", name="Recorded events")).to_contain_text(str(place))
    expect(record).to_have_count(0)
    expect(correct).to_have_count(0)
    if view.phone:
        problems = []
        check(page, "Custody after part rejection", problems)
        assert not problems, problems

    for route in ("handover", "correct"):
        page.goto(reverse(f"custody:{route}", kwargs=item))
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_role("link", name="Back to custody history")).to_be_visible()
        expect(dialog.locator("input[name=token]")).to_have_count(0)
        dialog.locator("[data-vr-documentation-toggle]").click()
        expect(help_article(page)).to_contain_text("A requisition hold allows")
        page.get_by_role("button", name="Close documentation", exact=True).click()
    page.goto(reverse("custody:history", kwargs=scope(case, second)))
    expect(record).to_be_visible()

    filters = {"record_type": event._meta.label_lower, "record": event.pk}
    page.goto(reverse("access_review:workspace", query=filters))
    expect(main).to_contain_text(case.number)
    open_help(page)
    expect(help_article(page)).to_contain_text(
        "An exact tie with a move leaves the patient unknown."
    )
    assert not page.console_errors, page.console_errors


def test_processing_keeps_earlier_counts_and_ends_after_part_rejection(page, sign_in_as, view):
    sign_in_as("supervisor")
    actor = User.objects.get(username="demo_supervisor")
    case = demo_cases(["DEMO-REQ-001"])["DEMO-REQ-001"]
    first, second = available(actor).filter(part__case=case, part__sequence=2)
    reason = create_reason(actor=actor, code="E2E-PROC", name="Synthetic processing example")
    issue = raised(actor, case, reason, first.part)
    pk = start(actor, first, second)
    page.goto(reverse("processing:workspace", args=[pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    open_help(page)
    expect(help_article(page)).to_contain_text("A requisition hold allows scanning and embedding.")
    page.get_by_role("button", name="Close documentation", exact=True).click()
    identifier = field(page, "Identifier")
    identifier.fill(first.identifier)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Counted")
    expect(page.locator("#scan-form")).to_contain_text(second.identifier)
    embedding = page.get_by_role("link", name=f"Record embedding for {second.identifier}")
    expect(embedding).to_be_visible()

    decided(actor, issue, "reject", reviewed_material=True)
    identifier.fill(second.identifier)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Work changed")
    expect(page.locator("#scan-form")).to_have_count(0)
    expect(embedding).to_have_count(0)
    roster = page.get_by_role("table", name="Expected cassettes")
    for cassette, status in [(first, "Counted"), (second, "Missing")]:
        row = roster.get_by_role("row").filter(has_text=cassette.identifier)
        expect(row).to_contain_text("Part rejected")
        expect(row).to_contain_text(status)
        expect(row).to_contain_text("Unavailable")
    if view.phone:
        problems = []
        check(page, "Processing after part rejection", problems)
        assert not problems, problems
    page.get_by_role("link", name="End processing run", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_contain_text("1 of 2 counted")
    expect(dialog).to_contain_text("1 missing")
    expect(dialog).to_contain_text("Part rejected")
    dialog.get_by_role("button", name="End processing run", exact=True).click()
    expect(page.locator(".vr-page-meta").get_by_text("Ended", exact=True)).to_be_visible()
    expect(roster.get_by_text("Part rejected", exact=True)).to_have_count(2)
    history = workspace(actor, run_id=pk)
    assert history.ended_at and history.counted == history.missing == 1
    assert [attempt.outcome for attempt in history.attempts] == ["stale", "matched"]
    assert not page.console_errors, page.console_errors


def test_rejection_of_a_counted_slide_requires_abandonment_and_keeps_history(
    page, sign_in_as, view
):
    sign_in_as("supervisor")
    actor = User.objects.get(username="demo_supervisor")
    case = two_part_case("E2E-STAIN-REJECTION")
    stain = create_stain(
        actor=actor,
        code="E2E-SR",
        name="Synthetic control example",
        kind="special",
        needs_control=True,
    )
    slides = []
    for part in case.parts.order_by("sequence"):
        slides.extend(
            prepare_from_part(
                actor=actor,
                case_id=case.pk,
                part_id=part.pk,
                first=1,
                count=1,
                kind="touch",
                stain=stain.pk,
            )
        )
    first, second = slides
    reason = create_reason(actor=actor, code="E2E-SRR", name="Synthetic stain run example")
    issue = raised(actor, case, reason, first.part)
    pk = start_stain_run(actor, first, second)
    page.goto(reverse("stain_runs:workspace", args=[pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    open_help(page)
    expect(help_article(page)).to_contain_text("A requisition hold allows scanning.")
    page.get_by_role("button", name="Close documentation", exact=True).click()
    identifier = field(page, "Identifier")
    identifier.fill(f"{case.number}-A-1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Counted")
    expect(page.locator("#scan-form")).to_contain_text(f"{case.number}-B-1")
    ending = page.get_by_role("link", name="End stain run", exact=True)
    expect(ending).to_be_visible()
    decided(actor, issue, "reject", reviewed_material=True)
    identifier.fill(f"{case.number}-B-1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Work changed")
    expect(page.locator("#scan-form")).to_have_count(0)
    expect(ending).to_have_count(0)
    roster = page.get_by_role("table", name="Expected slides")
    affected = roster.get_by_role("row").filter(has_text=f"{case.number}-A-1")
    expect(affected).to_contain_text("Counted")
    expect(affected).to_contain_text("Part rejected")
    expect(roster.get_by_role("row").filter(has_text=f"{case.number}-B-1")).to_contain_text(
        "Unscanned"
    )
    if view.phone:
        problems = []
        check(page, "Stain run after part rejection", problems)
        assert not problems, problems
    page.get_by_role("link", name="Abandon stain run", exact=True).click()
    dialog = page.get_by_role("dialog", name="Abandon stain run")
    expect(dialog).to_contain_text("Part rejected")
    field(dialog, "Reason").fill("The counted part was rejected.")
    dialog.get_by_role("button", name="Abandon stain run", exact=True).click()
    expect(page.locator(".vr-page-meta").get_by_text("Abandoned", exact=True)).to_be_visible()
    expect(affected).to_contain_text("Counted")
    expect(affected).to_contain_text("Part rejected")
    history = stain_runs.workspace(actor, run_id=pk)
    assert history.ended_at and history.counted == history.missing == 1
    assert [attempt.outcome for attempt in history.attempts] == ["stale", "matched"]
    assert stain_runs.available(actor).get(part__case=case).pk == second.pk
    assert not page.console_errors, page.console_errors


def test_requisition_hold_and_rejection_on_the_bench_and_at_review(page, demo, view):
    case = two_part_case("E2E-REQUISITION-BENCH")
    first, second = case.parts.order_by("sequence")
    pathologist = User.objects.get(username="demo_pathologist")
    accessioner = User.objects.get(username="demo_client_services")
    cutter = User.objects.get(username="demo_histotechnologist")
    reason = create_reason(
        actor=User.objects.get(username="demo_supervisor"),
        code="E2E-PART",
        name="Synthetic container mismatch",
    )
    routine = Stain.objects.get(code="HE")
    prepare_from_part(
        actor=cutter,
        case_id=case.pk,
        part_id=first.pk,
        first=1,
        count=1,
        kind="touch",
        stain=routine.pk,
    )
    give(case, pathologist)
    issue = raised(accessioner, case, reason, first)
    problems = []

    def open_page(name):
        page.goto(reverse(name, args=[case.pk]))

    sign_in(page, "demo_pathologists_assistant", demo.password)
    open_page("histology:case")
    expect(page.get_by_text("Requisition hold", exact=True)).to_be_visible()
    expect(page.get_by_text("On hold", exact=True)).to_be_visible()
    deficiency_link = page.get_by_role("link", name="Requisition deficiencies on the case page")
    expect(deficiency_link).to_have_attribute(
        "href", f"{reverse('cases:detail', args=[case.pk])}#requisition-deficiencies"
    )
    if view.phone:
        check(page, "Grossing with a held part", problems)

    page.get_by_role("link", name="Scan at grossing for part A").click()
    open_help(page)
    expect(help_article(page)).to_contain_text("You can verify labels during a requisition hold.")
    page.get_by_role("button", name="Close documentation", exact=True).click()
    field(page, "Identifier").fill(first.label)
    field(page, "Identifier").press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    page.get_by_role("link", name="Grossing page").click()
    expect(page.get_by_text("On hold", exact=True)).to_be_visible()

    page.get_by_role("link", name="Print labels").click()
    open_help(page)
    guide = help_article(page)
    expect(guide).to_contain_text("You can print during a requisition hold.")
    guide.get_by_text("Labels and PDF", exact=True).click()
    expect(guide.get_by_text("Once staff reject a part", exact=False)).to_be_visible()
    page.get_by_role("button", name="Close documentation", exact=True).click()
    held = page.get_by_role("checkbox", name=f"Select {first.label}", exact=True)
    remaining = page.get_by_role("checkbox", name=f"Select {second.label}", exact=True)
    held.check()
    remaining.check()
    decided(
        accessioner,
        issue,
        "reject",
        reviewed_material=True,
        condition="Specimen label detached.",
        disposition="Specimen rejected.",
    )
    # The rejection arrived while both labels were selected. Never issue a partial PDF.
    page.get_by_role("button", name="Open label PDF", exact=True).click()
    expect(page.get_by_role("main")).to_contain_text("The labels changed.")
    expect(held).to_have_count(0)
    expect(remaining).not_to_be_checked()
    assert not LabelIssue.objects.filter(part__case=case).exists()
    page.get_by_role("link", name="Slide labels", exact=True).click()
    expect(page.get_by_role("main")).to_contain_text("No eligible labels")
    expect(page.get_by_role("button", name="Open label PDF", exact=True)).to_have_count(0)
    send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Review preserved slide records.",
        seen_handoffs=0,
    )
    switch_to(page, cutter.username, demo.password)
    open_page("histology:slides")
    expect(page.get_by_text("Part rejected", exact=True)).to_be_visible()
    expect(page.get_by_text("A-1", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Scan preparations from part A")).to_have_count(0)
    expect(page.get_by_role("link", name="Scan preparations from part B")).to_be_visible()
    expect(page.get_by_role("link", name="Make preparations from part A")).to_have_count(0)
    expect(page.get_by_role("link", name="Make preparations from part B")).to_be_visible()
    if view.phone:
        check(page, "Slides from a rejected part", problems)

    open_page("histology:staining-case")
    expect(page.get_by_text("0 of 0 slides checked")).to_be_visible()
    expect(page.get_by_text("Review preserved slide records.", exact=False).first).to_be_visible()
    expect(page.get_by_role("link", name="Reject slide A-1")).to_have_count(0)
    expect(page.get_by_role("link", name="Verify identifier for slide A-1")).to_have_count(0)
    page.get_by_role("link", name="Case assembly").click()
    expect(page.get_by_role("main")).to_contain_text(
        "No slides for review. The count excludes slides from rejected parts"
    )
    expect(page.get_by_role("button", name="Start inventory")).to_have_count(0)
    page.get_by_role("main").get_by_role("link", name="Staining and checking", exact=True).click()
    page.get_by_role("button", name="Mark ready again").click()
    expect(page.get_by_text("The case is ready for review again.", exact=False)).to_be_visible()
    hold = raised(accessioner, case, reason, second)

    switch_to(page, pathologist.username, demo.password)
    open_page("signout:case")
    expect(page.get_by_text("Requisition hold", exact=True)).to_be_visible()
    page.get_by_role("link", name="Add a diagnosis", exact=True).click()
    expect(page.get_by_role("checkbox", name="A · Skin, left forearm")).to_have_count(0)
    page.get_by_role("checkbox", name="B · Skin, right shoulder").check()
    field(page, "Diagnosis").fill("Synthetic observation for the remaining part.")
    page.get_by_role("button", name="Save the diagnosis").click()
    expect(page.get_by_text("Diagnosis drafted.", exact=False)).to_be_visible()
    expect(page.get_by_role("link", name="Sign out", exact=True)).to_have_count(0)
    open_page("signout:preview")
    history = page.get_by_role("region", name="Specimen condition and disposition")
    expect(history.get_by_text(GROSS["A"], exact=True)).to_be_visible()
    expect(page.get_by_text("Specimen label detached.", exact=True)).to_be_visible()
    expect(page.get_by_text("Specimen rejected.", exact=True)).to_be_visible()
    expect(page.get_by_text("No diagnosis drafted yet", exact=True)).to_have_count(0)
    if view.phone:
        check(page, "Preview with a rejected part", problems)
    open_page("reports:sign")
    expect(page.get_by_text("Cannot sign yet", exact=True)).to_be_visible()
    expect(deficiency_link).to_be_visible()
    expect(field(page, "Your password")).to_have_count(0)

    decided(accessioner, hold)
    open_page("signout:case")
    sign = page.get_by_role("link", name="Sign out", exact=True)
    expect(sign).to_be_visible()
    if view.phone:
        check(page, "Review with a rejected part", problems)
    sign.click()
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Sign out", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    expect(page.get_by_text("Specimen rejected.", exact=True)).to_be_visible()
    assert not problems, problems
    assert not page.console_errors, page.console_errors
