"""Review, add to and correct marker results on a synthetic demonstration case."""

import pytest
from conftest import View
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import Page, expect
from test_diagnosis import switch_to
from test_further_addendum import help_for
from test_keyboard_focus import assert_focus_ring
from test_portal_reports import download
from test_report_addenda import check_layout
from test_sign_out import header, sign_button

pytestmark = pytest.mark.django_db(transaction=True)


def test_marker_review_addendum_and_correction(page: Page, demo, view: View, mailoutbox):
    from django.urls import reverse

    from accounts.models import User
    from cases.seed import demo_cases
    from catalog import services as setup
    from histology.models import Slide
    from reports.models import ReportVersion
    from reports.tests.further_addenda import RESULTS, TEXT
    from reports.tests.test_marker_issuance import VALUES, completed, ordinary, record

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    signer = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    bench = User.objects.get(username="demo_histotechnologist")
    stain = setup.create_stain(
        actor=supervisor,
        code="EXAMPLE-ISH",
        name="Demonstration marker",
        kind="ish",
        supplier="Example internal supplier",
    )
    choice = setup.create_marker_choice(actor=supervisor, code="M-EX", name="Demonstration choice")
    label = "Demonstration choice (M-EX, revision 1)"
    source = Slide.objects.get(part__case=case, checked_at__isnull=False)
    slide = ordinary(bench, case, source, stain)
    shared = record(signer, case, slide_id=slide.pk, **VALUES)
    sign_in(page, signer.username, demo.password)
    page.goto(reverse("reports:sign", args=[case.pk]))
    main = page.get_by_role("main")
    shared_panel = main.get_by_role("region", name="Marker results", exact=True)
    expect(shared_panel).to_contain_text(shared.output)
    expect(shared_panel).to_contain_text("+0.00 example units")
    expect(main).not_to_contain_text(stain.supplier)
    check_layout(page, view, "Shared marker review")
    help_for(page, "reports-sign", "Marker results")
    password = field(page, "Your password")
    password.fill(demo.password)
    sign_button(page).press("Enter")
    expect(main.get_by_role("heading", name=f"{case.number}-R1", level=1)).to_be_visible()
    expect(shared_panel).to_contain_text(VALUES["narrative"])
    original = ReportVersion.objects.get(report__case=case)
    selected = completed(signer, bench, case, original, stain)
    linked = reverse(
        "reports:add_addendum", args=[original.number], query={"completion": selected.pk}
    )
    page.goto(linked)
    added_panel = main.get_by_role("region", name="Addendum marker results", exact=True)
    expect(added_panel).to_contain_text("No result recorded")
    expect(main).not_to_contain_text(VALUES["narrative"])
    entry = added_panel.get_by_role("link", name="Record marker result")
    review = header(page).get_by_role("button", name="Review addendum", exact=True)
    check_layout(page, view, "Empty addendum marker", primary=review, links=(entry,))
    help_for(page, "reports-addendum", "Record marker result")
    field(page, "Addendum text").fill(TEXT)
    field(page, "Further-work results").fill(RESULTS)
    assert_focus_ring(entry)
    with page.context.expect_page() as opened:
        entry.press("Enter")
    editor = opened.value
    editor.set_viewport_size(view.viewport)
    editor.emulate_media(color_scheme=view.theme)
    dialog = editor.get_by_role("dialog", name="Record marker result", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(selected.output)
    additional = "Demonstration additional observation."
    field(dialog, "Result text").fill(additional)
    dialog.get_by_role("button", name="Save marker result").press("Enter")
    expect(editor).to_have_url(linked)
    expect(editor.get_by_role("main")).to_contain_text(additional)
    editor.close()
    expect(field(page, "Addendum text")).to_have_value(TEXT)
    expect(field(page, "Further-work results")).to_have_value(RESULTS)
    review.press("Enter")
    expect(added_panel).to_contain_text(additional)
    expect(entry).to_have_count(0)
    expect(main).not_to_contain_text(VALUES["narrative"])
    sign = header(page).get_by_role("button", name="Sign addendum", exact=True)
    check_layout(page, view, "Review additional marker", primary=sign)
    password.fill(demo.password)
    sign.press("Enter")
    expect(main.get_by_role("heading", name=f"{case.number}-R2", level=1)).to_be_visible()
    expect(added_panel).to_contain_text(additional)
    expect(shared_panel).to_contain_text(VALUES["narrative"])
    expect(main.locator('a[href*="/markers/"]')).to_have_count(0)
    header(page).get_by_role("link", name="Amend report").press("Enter")
    pick(
        field(page, "Category"),
        label="Other information relevant to care corrected (DEMO-CARE-DETAIL)",
    )
    field(page, "Reason").fill("Correct the demonstration marker result.")
    header(page).get_by_role("button", name="Open amendment").press("Enter")
    output = selected.output
    result = field(page, f"Marker result ({output})")
    intensity = field(page, f"Marker intensity ({output})")
    clear = field(page, f"Clear marker text ({output})")
    save = header(page).get_by_role("button", name="Save changes")
    expect(main).not_to_contain_text(additional)
    expect(main).not_to_contain_text(VALUES["narrative"])
    expect(page.locator("[data-vr-kept]")).to_have_count(0)
    check_layout(page, view, "Marker correction form", primary=save)
    help_for(page, "reports-amend", "Marker intensity")
    pick(result, label=label)
    clear.check()
    intensity.fill("1e-3")
    save.press("Enter")
    expect(intensity).to_be_focused()
    expect(intensity).to_have_attribute("aria-invalid", "true")
    expect(clear).to_be_checked()
    expect(intensity).to_have_value("1e-3")
    expect(native_select(result).locator("option:checked")).to_have_text(label)
    intensity.fill("-0.000")
    save.press("Enter")
    review = header(page).get_by_role("button", name="Review amendment")
    expect(review).to_be_visible()
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason="Retire the demonstration choice.",
        is_active=False,
    )
    review.press("Enter")
    changes = main.get_by_role("region", name="Review amendment")
    expect(changes).to_contain_text(label)
    expect(changes).to_contain_text("Cleared")
    expect(changes).to_contain_text("-0.000")
    expect(main).not_to_contain_text(additional)
    sign = header(page).get_by_role("button", name="Sign amendment")
    check_layout(page, view, "Marker correction review", primary=sign)
    password.fill(demo.password)
    sign.press("Enter")
    expect(main.get_by_role("heading", name=f"{case.number}-R3", level=1)).to_be_visible()
    issued = ReportVersion.objects.get(report__case=case, sequence=3)
    corrected = main.get_by_role("region", name="Corrected addendum marker results", exact=True)
    expect(corrected).to_contain_text(label)
    expect(corrected).to_contain_text("-0.000")
    expect(corrected).to_contain_text(issued.number)
    expect(corrected).not_to_contain_text(additional)
    expect(added_panel).to_contain_text(additional)
    expect(added_panel).not_to_contain_text(label)
    expect(shared_panel).to_contain_text(VALUES["narrative"])
    check_layout(page, view, "Corrected and preserved marker results")
    help_for(page, "reports-version", "Corrected addendum marker results")
    switch_to(page, "demo_client", demo.password)
    page.goto(reverse("portal:case", args=[case.pk]))
    expect(main).not_to_contain_text(additional)
    url = reverse("portal:download", args=[issued.number])
    download(page, main.locator("tbody tr").filter(has=page.locator(f'a[href="{url}"]')), issued)
    assert not mailoutbox and not page.console_errors
