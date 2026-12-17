"""A supervisor finds and compares a synthetic pair, merges it and checks both histories."""

import re

import pytest
from conftest import View
from playwright.sync_api import Page, expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)
REASON = "Confirmed the same registration at two demonstration receptions."


def inspect_layout(page: Page, view: View, where, problems):
    if view.phone:
        for width in (360, 430):
            page.set_viewport_size({**view.viewport, "width": width})
            check(page, f"{where} at {width}", problems)
        page.set_viewport_size(view.viewport)
    else:
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def inspect_help(page: Page, title, task):
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    drawer = page.locator("#vr-documentation")
    expect(drawer.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(drawer.locator("#vr-help-tasks")).to_contain_text(task)
    page.keyboard.press("Escape")
    expect(drawer).not_to_be_visible()


def inspect_merge_controls(page: Page, view: View, problems):
    main = page.get_by_role("main")
    columns = main.get_by_role("button", name="Columns", exact=True)
    opener = main.get_by_role("button", name="Filter and sort", exact=True)
    sheet = main.get_by_role("dialog", name="Filter and sort")
    if view.phone:
        opener.press("Enter")
        expect(sheet).to_be_focused()
        inspect_layout(page, view, "merge history sort sheet", problems)
    expect(main.get_by_role("button", name="Apply", exact=True)).to_have_count(0)
    columns.press("Space")
    dialog = page.get_by_role("dialog", name="Columns")
    expect(dialog.get_by_role("checkbox", name="Reason", exact=True)).to_be_visible()
    # Bootstrap moves focus into the dialog after its opening transition.
    expect(dialog).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener if view.phone else columns).to_be_focused()

    # Opening Columns from a phone closes the sheet. Reopen it to use the sort links.
    if view.phone:
        page.keyboard.press("Enter")
        expect(sheet).to_be_focused()
    controls = sheet if view.phone else main.get_by_role("table")
    controls.get_by_role("link", name="Record merged", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(r"[?&]sort=merged(?:&|$)"))
    expect(main.locator('th[data-vr-col="merged"]')).to_have_attribute("aria-sort", "ascending")
    if view.phone:
        expect(main.locator(".vr-filter-summary")).to_contain_text("Sorted by Record merged")


def test_merge_from_the_duplicate_worklist(page: Page, sign_in_as, view: View):
    from accounts.models import User
    from core.models import AccessRecord
    from patients.models import Patient, PatientMerge
    from patients.services import add_identifier

    kept = Patient.objects.get(family_name="Demo-NAKAMURA")
    merged = Patient.objects.get(family_name="Demo-Nakamura")
    # A different active patient received the same whole number from a different issuer
    # while the duplicate was inactive. The reviewer must confirm this separate fact.
    unrelated = Patient.objects.filter(is_active=True).exclude(pk=kept.pk).order_by("pk").first()
    source_id = merged.identifiers.get(value="DEMO-000609")
    add_identifier(
        actor=User.objects.get(username="demo_supervisor"),
        patient_id=unrelated.pk,
        scheme=source_id.scheme_id,
        value=source_id.value,
        issuer="Second example issuer",
    )
    sign_in_as("supervisor")
    problems = []
    page.goto("/patients/")
    inspect_help(page, "Patients", "Check for a duplicate")
    page.get_by_role("link", name="Possible duplicates").click()
    main = page.get_by_role("main")
    expect(main.get_by_text("Same name and date of birth").first).to_be_visible()
    expect(main.get_by_text("Same identifier:", exact=False).first).to_be_visible()
    expect(main).not_to_contain_text(merged.family_name)
    expect(main).not_to_contain_text("DEMO-000608")
    inspect_layout(page, view, "duplicate groups", problems)
    inspect_help(page, "Possible duplicates", "Check a possible duplicate")
    # Check both restoration paths independently of whether this browser caches the page.
    for event in ("pagehide", "pageshow"):
        page.evaluate(
            "type => window.dispatchEvent(new PageTransitionEvent(type, {persisted:true}))", event
        )
        expect(main).to_contain_text("Hidden after leaving the page")
        expect(main).not_to_contain_text(kept.number)
        expect(main).not_to_contain_text(merged.number)
        expect(main.get_by_role("table")).to_have_count(0)
        page.reload()
        expect(main.get_by_role("link", name=f"Merge into {kept.number}").first).to_be_visible()
    matches = AccessRecord.objects.filter(
        kind="found", object_type="patients.patient", object_id=str(kept.pk)
    )
    before = matches.count()
    main.get_by_role("link", name="Merged records", exact=True).click()
    expect(main.get_by_role("heading", level=1)).to_have_text("Merged records")
    expect(main.get_by_text("No merged records", exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Merge two records")).to_be_visible()
    for name in ("Apply", "Filter and sort", "Columns"):
        expect(main.get_by_role("button", name=name, exact=True)).to_have_count(0)
    inspect_layout(page, view, "empty merge history", problems)
    page.go_back()
    expect(main.get_by_role("heading", level=1)).to_have_text("Possible duplicates")
    if matches.count() == before:
        expect(main).to_contain_text("Hidden after leaving the page")
        expect(main).not_to_contain_text(merged.number)
        page.reload()
    assert matches.count() > before
    main.get_by_role("link", name=f"Merge into {kept.number}").first.click()

    expect(main.get_by_role("heading", name="Record kept")).to_be_visible()
    expect(main.get_by_role("heading", name="Record merged")).to_be_visible()
    expect(main).to_contain_text("Other patients with a matching identifier")
    expect(main).to_contain_text(unrelated.number)
    expect(main).not_to_contain_text(source_id.value)
    expect(main).not_to_contain_text("Second example issuer")
    inspect_layout(page, view, "comparison", problems)
    inspect_help(page, "Merge patient records", "Check the pair and merge the duplicate")
    main.get_by_role("button", name="Reveal the name of the record kept").click()
    expect(main).to_contain_text(kept.family_name)
    main.get_by_role("button", name="Reveal the date of birth of the record merged").click()
    expect(page.locator("#merge-merged-birth")).to_contain_text("Reveal recorded.")
    expect(main).not_to_contain_text(kept.family_name)
    assert kept.family_name not in page.url and "DEMO-000608" not in page.url

    main.get_by_label("Reason", exact=False).fill(REASON)
    main.get_by_role("button", name="Merge records", exact=True).click()
    expect(main.get_by_text("Confirm that both records are the same person.").first).to_be_visible()
    expect(main.get_by_label("Reason", exact=False)).to_have_value(REASON)
    assert not PatientMerge.objects.exists()
    confirmed = main.get_by_role("checkbox", name="I checked that both records are the same person")
    confirmed.check()
    main.get_by_role("button", name="Merge records", exact=True).click()
    expect(main).to_contain_text("Confirm that the other patients listed are different people")
    expect(confirmed).not_to_be_checked()
    assert not PatientMerge.objects.exists()
    main.get_by_role("checkbox", name="I checked that the other patients listed").check()
    confirmed.check()
    main.get_by_role("button", name="Merge records", exact=True).click()
    expect(main.get_by_role("heading", level=1, name=kept.number)).to_be_visible()
    expect(main).to_contain_text("Another record merged into this one")
    expect(main).to_contain_text(REASON)
    inspect_layout(page, view, "survivor", problems)
    inspect_help(page, "Patient", "Find a case after a merge")
    assert PatientMerge.objects.get().identifiers_moved == 1
    assert PatientMerge.objects.get().identifiers_left == 1

    page.goto("/patients/merges/")
    expect(main.get_by_role("row").filter(has_text=merged.number)).to_contain_text(kept.number)
    inspect_layout(page, view, "merge history", problems)
    inspect_help(page, "Merged records", "Find a merge by patient number")
    inspect_merge_controls(page, view, problems)
    main.get_by_role("link", name=merged.number).click()
    expect(main).to_contain_text("This record was merged into")
    expect(main).to_contain_text("Merged into another record")
    expect(main).not_to_contain_text("Reactivate patient")
    inspect_layout(page, view, "merged record", problems)
    page.goto("/patients/duplicates/")
    expect(main).to_contain_text("No possible duplicates")
    main.get_by_role("link", name="Merge two records").click()
    expect(main.get_by_label("Record to keep", exact=False)).to_be_visible()
    inspect_layout(page, view, "choose by number", problems)
    inspect_help(page, "Merge patient records", "Choose the records by patient number")
    main.get_by_label("Record to keep", exact=False).fill(kept.number)
    other = main.get_by_label("Record to merge into it", exact=False)
    other.fill("DEMO-000608")
    main.get_by_role("button", name="Continue", exact=True).click()
    expect(
        main.get_by_text("No patient record has that number.", exact=False).first
    ).to_be_visible()
    assert "DEMO-000608" not in page.url and kept.number not in page.url
    other.fill(merged.number)
    main.get_by_role("button", name="Continue", exact=True).click()
    expect(main).to_contain_text("already merged into another record")
    assert merged.number not in page.url and kept.number not in page.url
    assert (
        AccessRecord.objects.filter(
            kind="revealed",
            object_type="patients.patient",
            object_id=str(kept.pk),
        ).count()
        >= 2
    )
    assert not problems, "\n".join(problems)
    assert not page.console_errors
