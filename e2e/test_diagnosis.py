"""Draft a case's diagnosis part by part (the signout app), in the browser: the case's pathologist
adds and changes diagnoses in the form dialog over the review page, beside each part's gross
description, removes one after confirming, reads the draft history, previews the report, a stale
Change form saves nothing and keeps what was typed, other roles see no controls (a
histotechnologist not even the text), and the pages fit a phone (dark) and a desktop (light).
Synthetic data only."""

import re
from datetime import timedelta

import pytest
from helpers import field, make_user, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check as phone_check

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "e2e-diagnosis-password-7731!"
DESKTOP_WIDE = {"width": 1280, "height": 860}
PHONE = {"width": 390, "height": 844}
LAYOUTS = [
    pytest.param((PHONE, "dark"), id="phone-dark"),
    pytest.param((DESKTOP_WIDE, "light"), id="desktop-light"),
]
SITES = ["Skin, left forearm", "Skin, right shoulder"]
GROSS = {
    "A": "Punch biopsy, 4 mm, bisected, submitted in one cassette.",
    "B": "Shave biopsy, 8 mm, inked, submitted in one cassette.",
}
OVERFLOW = "() => document.documentElement.scrollWidth - window.innerWidth"


# --- Fixture data, through the domain services --------------------------------------------------


def pathologist(username: str):
    return make_user(username, PASSWORD, "pathologist")


def two_part_case(reference: str):
    """A synthetic case of two grossed parts (A and B), Ready for review."""
    from django.utils import timezone

    from accounts.models import User
    from cases.models import Case
    from cases.services import accession_case
    from catalog.models import CaseType, Fixative, Priority, Procedure
    from clients.models import Client
    from histology.services import gross_part
    from patients.models import Patient

    received = timezone.now() - timedelta(hours=2)
    created = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=Client.objects.get(account_number="EXDERM"),
        case_type=CaseType.objects.get(code="SURG"),
        priority=Priority.objects.get(code="ROUTINE"),
        patient=Patient.objects.order_by("pk").first(),
        submitter_reference=reference,
        collected_on=timezone.localdate(received),
        received_at=received,
        received_via="courier",
        parts=[
            {
                "site_text": site,
                "procedure": Procedure.objects.get(code="PUNCH"),
                "fixative": Fixative.objects.get(code="NBF"),
            }
            for site in SITES
        ],
    )
    case = Case.objects.get(pk=created.pk)
    assistant = User.objects.get(username="demo_pathologists_assistant")
    for part, text in zip(case.parts.order_by("sequence"), GROSS.values(), strict=True):
        gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=part.pk,
            description=text,
            submission="none",
            tissue_kept=True,
            blocks=[],
        )
    return case


def give(case, person):
    from accounts.models import User
    from signout.services import assign_case

    return assign_case(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        pathologist=person.pk,
        seen=None,
        reason="",
    )


def assigned_case(reference: str, person):
    case = two_part_case(reference)
    give(case, person)
    return case


def part_ids(case, *letters):
    return [case.parts.get(designator=letter).pk for letter in letters]


def draft(case, person, letters, text, *, microscopic="", comment=""):
    """A diagnosis draft saved the way the form does."""
    from signout.diagnosis import save_diagnosis

    return save_diagnosis(
        actor=person,
        case_id=case.pk,
        parts=part_ids(case, *letters),
        text=text,
        microscopic=microscopic,
        comment=comment,
    )


def switch_to(page: Page, username: str, password: str) -> None:
    page.context.clear_cookies()
    sign_in(page, username, password)


def diagnosis_panel(page: Page):
    return page.get_by_role("region", name="Diagnosis", exact=True)


def history_panel(page: Page):
    return page.get_by_role("region", name="Draft history")


def open_review(page: Page, case) -> None:
    """Open the review page from the Worklist, as the pathologist does."""
    nav = page.locator("#vr-nav")
    if not nav.is_visible():
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
    nav.get_by_role("link", name="Worklist", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Worklist")).to_be_visible()
    page.get_by_role("link", name=case.number, exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=re.compile(re.escape(case.number)))
    ).to_be_visible()


def editor(page: Page, title: str):
    """The draft editor, open in the shared form dialog under `title`."""
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text(title)
    return dialog


def part_box(scope, letter: str):
    return scope.get_by_role("checkbox", name=re.compile(rf"^{letter} ·"))


def fill_diagnosis(scope, text=None, microscopic=None, comment=None) -> None:
    for name, value in (
        ("Diagnosis", text),
        ("Microscopic description", microscopic),
        ("Comment", comment),
    ):
        if value is not None:
            field(scope, name).fill(value)


def save_form(scope) -> None:
    scope.get_by_role("button", name="Save the diagnosis", exact=True).click()


def check(page: Page, where: str, problems: list) -> None:
    """No sideways scrolling at any width; a phone's controls are also at least 44 px tall."""
    if page.viewport_size["width"] < 576:
        phone_check(page, where, problems)
    elif page.evaluate(OVERFLOW) > 0:
        problems.append(f"{where}: page scrolls sideways")


def thumb(control, size, name: str) -> None:
    """The primary action sits in the thumb bar: the bottom quarter of the screen, 44 px tall."""
    box = control.bounding_box()
    assert box["y"] > size["height"] * 0.75 and box["height"] >= 44, (name, box)


def drafts_of(case):
    from signout.models import Diagnosis

    return Diagnosis.objects.filter(case=case)


# --- 1. Add, add another, change ------------------------------------------------------------------


def test_the_pathologist_drafts_a_diagnosis_per_part_and_changes_it(page: Page, demo):
    person = pathologist("e2e_diagnosis_author")
    case = assigned_case("E2E-DIAGNOSIS-DRAFT", person)

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    expect(diagnosis_panel(page)).to_contain_text("No diagnosis is drafted yet.")
    page.get_by_role("link", name="Add a diagnosis", exact=True).first.click()
    form = editor(page, f"Add a diagnosis to {case.number}")
    # The case's specimen parts, gross descriptions included, sit beside the form.
    expect(form.get_by_role("region", name="Specimen parts", exact=True)).to_contain_text(
        GROSS["A"]
    )
    expect(form.get_by_role("region", name="Clinical information", exact=True)).to_be_visible()
    part_box(form, "A").check()
    fill_diagnosis(
        form,
        "Compound melanocytic nevus, completely excised.",
        "Nests of bland melanocytes at the dermoepidermal junction.",
        "Correlate with the clinical impression.",
    )
    save_form(form)

    expect(page.get_by_text("Diagnosis drafted.")).to_be_visible()
    expect(diagnosis_panel(page)).to_contain_text("Compound melanocytic nevus, completely excised.")
    expect(diagnosis_panel(page)).to_contain_text("Nests of bland melanocytes")
    expect(diagnosis_panel(page)).to_contain_text("Correlate with the clinical impression.")
    expect(diagnosis_panel(page)).to_contain_text("Revision 1")
    expect(diagnosis_panel(page)).to_contain_text("No diagnosis yet for part B.")
    expect(history_panel(page)).to_contain_text("Diagnosis of part A, revision 1")

    # A second diagnosis covers part B: part A is no longer offered.
    page.get_by_role("link", name="Add a diagnosis", exact=True).first.click()
    form = editor(page, f"Add a diagnosis to {case.number}")
    expect(part_box(form, "A")).to_have_count(0)
    part_box(form, "B").check()
    fill_diagnosis(form, "Seborrheic keratosis.")
    save_form(form)
    expect(page.get_by_text("Diagnosis drafted.")).to_be_visible()
    expect(diagnosis_panel(page)).to_contain_text("Seborrheic keratosis.")
    expect(page.get_by_role("link", name="Add a diagnosis", exact=True)).to_have_count(0)
    expect(history_panel(page)).to_contain_text("Diagnosis of part B, revision 1")

    # Change the first: it still covers A, with the text edited.
    page.get_by_role("link", name="Change the diagnosis of part A", exact=True).click()
    form = editor(page, f"Change the diagnosis of {case.number}")
    expect(part_box(form, "A")).to_be_checked()
    expect(field(form, "Diagnosis")).to_have_value(
        "Compound melanocytic nevus, completely excised."
    )
    # Nothing changed: refused in the dialog, nothing saved.
    save_form(form)
    expect(form.get_by_text("Nothing was changed")).to_be_visible()
    fill_diagnosis(form, "Compound melanocytic nevus with mild atypia, completely excised.")
    save_form(form)

    expect(page.get_by_text("Diagnosis changed.")).to_be_visible()
    expect(diagnosis_panel(page)).to_contain_text("mild atypia")
    expect(diagnosis_panel(page)).to_contain_text("Revision 2")
    expect(history_panel(page)).to_contain_text("Diagnosis of part A, revision 2")
    expect(history_panel(page)).to_contain_text("Diagnosis of part A, revision 1")
    assert drafts_of(case).count() == 2
    assert page.console_errors == []


# --- 2. Remove ------------------------------------------------------------------------------------


def test_a_removed_draft_frees_its_part_and_the_history_keeps_the_removal(page: Page, demo):
    person = pathologist("e2e_diagnosis_remover")
    case = assigned_case("E2E-DIAGNOSIS-REMOVE", person)
    draft(case, person, "A", "Lentigo simplex.")
    draft(case, person, "B", "Dermal scar.")

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    expect(page.get_by_role("link", name="Add a diagnosis", exact=True)).to_have_count(0)
    removal = drafts_of(case).get(text="Lentigo simplex.")
    confirm = page.locator(f"#remove-diagnosis-{removal.pk}")
    remove = page.get_by_role("button", name="Remove the diagnosis of part A", exact=True)
    # Remove asks first: Cancel leaves the draft as it is.
    remove.click()
    expect(confirm).to_be_visible()
    expect(confirm.get_by_role("heading", name="Remove the diagnosis of part A?")).to_be_visible()
    confirm.get_by_role("button", name="Cancel", exact=True).click()
    expect(confirm).to_be_hidden()
    removal.refresh_from_db()
    assert removal.removed_at is None
    remove.click()
    confirm.get_by_role("button", name="Remove the diagnosis of part A", exact=True).click()

    expect(page.get_by_text("Diagnosis removed.")).to_be_visible()
    expect(diagnosis_panel(page)).not_to_contain_text("Lentigo simplex.")
    expect(diagnosis_panel(page)).to_contain_text("Dermal scar.")
    expect(diagnosis_panel(page)).to_contain_text("No diagnosis yet for part A.")
    expect(history_panel(page)).to_contain_text("Diagnosis of part A removed")
    expect(history_panel(page)).to_contain_text("Diagnosis of part A, revision 1")

    page.get_by_role("link", name="Add a diagnosis", exact=True).first.click()
    form = editor(page, f"Add a diagnosis to {case.number}")
    expect(part_box(form, "A")).to_be_visible()
    expect(part_box(form, "B")).to_have_count(0)
    assert page.console_errors == []


# --- 3. Preview -----------------------------------------------------------------------------------


def test_the_preview_shows_each_part_and_the_parts_without_a_diagnosis(page: Page, demo):
    person = pathologist("e2e_diagnosis_previewer")
    case = assigned_case("E2E-DIAGNOSIS-PREVIEW", person)
    draft(case, person, "A", "Blue nevus.", microscopic="Pigmented dendritic melanocytes.")

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    page.get_by_role("link", name="Preview the report", exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=f"Report preview of {case.number}")
    ).to_be_visible()
    expect(page.get_by_text("Draft, not signed")).to_be_visible()
    report = page.get_by_role("region", name="Diagnosis", exact=True)
    expect(
        report.get_by_role("heading", level=3, name=re.compile(r"^A: Skin, left forearm"))
    ).to_be_visible()
    expect(
        report.get_by_role("heading", level=3, name=re.compile(r"^B: Skin, right shoulder"))
    ).to_be_visible()
    expect(report).to_contain_text("Blue nevus.")
    expect(report).to_contain_text("Pigmented dendritic melanocytes.")
    expect(report).to_contain_text(GROSS["A"])
    expect(report).to_contain_text(GROSS["B"])
    expect(report).to_contain_text("No diagnosis drafted yet")
    expect(report).to_contain_text("Sign-out will need a diagnosis for part B.")

    # Covering both parts together gives one section.
    draft(case, person, "B", "Dermal scar.")
    page.reload()
    expect(report).not_to_contain_text("No diagnosis drafted yet")
    expect(report).not_to_contain_text("Sign-out will need")
    page.get_by_role("link", name="Back to the case", exact=True).click()
    expect(diagnosis_panel(page)).to_contain_text("Dermal scar.")
    assert page.console_errors == []


# --- 4. A stale Change form -----------------------------------------------------------------------


def test_a_stale_change_form_saves_nothing_and_keeps_what_was_typed(page: Page, demo):
    person = pathologist("e2e_diagnosis_stale")
    case = assigned_case("E2E-DIAGNOSIS-STALE", person)
    saved = draft(case, person, "A", "Original diagnosis.")
    url = f"/review/cases/{case.pk}/diagnoses/{saved.pk}/"

    sign_in(page, person.username, PASSWORD)
    title = f"Change the diagnosis of {case.number}"
    page.goto(url)  # the address opens the same dialog
    form = editor(page, title)
    typed = "Typed in the first page, never saved."
    fill_diagnosis(form, typed)

    other = page.context.new_page()
    other.goto(url)
    other_form = editor(other, title)
    fill_diagnosis(other_form, "Saved from the second page.")
    save_form(other_form)
    expect(other.get_by_text("Diagnosis changed.")).to_be_visible()
    other.close()

    save_form(form)
    expect(form.locator("#vr-form-title")).to_have_text(title)
    notice = form.get_by_role("status").filter(has_text="Saved meanwhile")
    expect(notice).to_contain_text("revision 2")
    expect(notice).to_contain_text("Saved from the second page.")
    expect(notice).to_contain_text("Microscopic description")
    expect(field(form, "Diagnosis")).to_have_value(typed)
    saved.refresh_from_db()
    assert (saved.revision, saved.text) == (2, "Saved from the second page.")

    # The form now carries the saved revision: saving again works.
    save_form(form)
    expect(page.get_by_text("Diagnosis changed.")).to_be_visible()
    expect(diagnosis_panel(page)).to_contain_text(typed)
    expect(diagnosis_panel(page)).to_contain_text("Revision 3")
    saved.refresh_from_db()
    assert (saved.revision, saved.text) == (3, typed)
    assert drafts_of(case).count() == 1


# --- 5. Who sees what -----------------------------------------------------------------------------


def test_only_the_cases_pathologist_drafts_and_a_histotechnologist_reads_no_text(page: Page, demo):
    owner = pathologist("e2e_diagnosis_owner")
    colleague = pathologist("e2e_diagnosis_colleague")
    case = assigned_case("E2E-DIAGNOSIS-ROLES", owner)
    saved = draft(case, owner, "A", "Confidential draft wording.")

    # A pathologist who is not the case's pathologist reads, but cannot add, change or remove.
    sign_in(page, colleague.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    expect(diagnosis_panel(page)).to_contain_text("Confidential draft wording.")
    expect(page.get_by_role("link", name="Add a diagnosis")).to_have_count(0)
    expect(page.get_by_role("link", name=re.compile("^Change"))).to_have_count(0)
    expect(page.get_by_role("button", name="Remove", exact=True)).to_have_count(0)
    page.goto(f"/review/cases/{case.pk}/diagnoses/new/")
    expect(page).to_have_url(re.compile(rf"/review/cases/{case.pk}/$"))
    expect(page.get_by_text("Only the case's pathologist drafts its diagnosis.")).to_be_visible()
    page.goto(f"/review/cases/{case.pk}/diagnoses/{saved.pk}/")
    expect(page).to_have_url(re.compile(rf"/review/cases/{case.pk}/$"))

    # A histotechnologist learns a draft exists, not what it says.
    switch_to(page, "demo_histotechnologist", demo.password)
    page.goto(f"/review/cases/{case.pk}/")
    expect(diagnosis_panel(page)).to_contain_text("A diagnosis is being drafted")
    expect(page.get_by_text("Confidential draft wording.")).to_have_count(0)
    expect(page.get_by_role("link", name="Add a diagnosis")).to_have_count(0)
    expect(page.get_by_role("link", name="Preview the report")).to_have_count(0)
    expect(page.get_by_role("region", name="Draft history")).to_have_count(0)
    assert page.console_errors == []


# --- 6. Phone and desktop -------------------------------------------------------------------------


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_diagnosis_pages_fit_the_screen(page: Page, demo, layout):
    size, theme = layout
    phone = size["width"] < 576
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    person = pathologist("e2e_diagnosis_layout")
    case = assigned_case("E2E-DIAGNOSIS-LAYOUT", person)
    draft(case, person, "A", "Compound melanocytic nevus.", microscopic="Nests of melanocytes.")
    problems = []

    sign_in(page, person.username, PASSWORD)
    open_review(page, case)
    add = page.get_by_role("link", name="Add a diagnosis", exact=True).first
    expect(add).to_be_visible()
    check(page, "Review page", problems)
    if phone:
        thumb(add, size, "Add a diagnosis")
    add.click()
    form = editor(page, f"Add a diagnosis to {case.number}")
    expect(form.get_by_role("region", name="Specimen parts", exact=True)).to_contain_text(
        GROSS["A"]
    )
    check(page, "Diagnosis form", problems)

    page.goto(f"/review/cases/{case.pk}/preview/")
    expect(page.get_by_text("Draft, not signed")).to_be_visible()
    check(page, "Report preview", problems)
    assert not problems, "\n".join(problems)
    assert page.console_errors == []


# --- 7. Many parts, the parts filter, and Remove without scripts ---------------------------------


def many_part_case(reference: str, count: int):
    """A synthetic case of `count` ungrossed parts, accessioned through the same service."""
    from django.utils import timezone

    from accounts.models import User
    from cases.models import Case
    from cases.services import accession_case
    from catalog.models import CaseType, Fixative, Priority, Procedure
    from clients.models import Client
    from patients.models import Patient

    received = timezone.now() - timedelta(hours=2)
    created = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=Client.objects.get(account_number="EXDERM"),
        case_type=CaseType.objects.get(code="SURG"),
        priority=Priority.objects.get(code="ROUTINE"),
        patient=Patient.objects.order_by("pk").first(),
        submitter_reference=reference,
        collected_on=timezone.localdate(received),
        received_at=received,
        received_via="courier",
        parts=[
            {
                "site_text": f"Example tissue {n:02}",
                "procedure": Procedure.objects.get(code="PUNCH"),
                "fixative": Fixative.objects.get(code="NBF"),
            }
            for n in range(count)
        ],
    )
    return Case.objects.get(pk=created.pk)


def many_part_draft(reference: str, person, count: int):
    case = many_part_case(reference, count)
    give(case, person)
    letters = list(case.parts.order_by("sequence").values_list("designator", flat=True))
    return case, draft(case, person, letters, "One finding for every part.")


@pytest.mark.parametrize("width", [360, 1280])
def test_the_confirmation_for_a_draft_of_many_parts_fits_its_dialog(page: Page, demo, width):
    person = pathologist(f"e2e_diagnosis_many_{width}")
    case, saved = many_part_draft(f"E2E-DIAGNOSIS-MANY-{width}", person, 26)

    page.set_viewport_size({"width": width, "height": 850})
    sign_in(page, person.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    confirm = page.locator(f"#remove-diagnosis-{saved.pk}")
    page.get_by_role("button", name=re.compile(r"^Remove the diagnosis of parts A")).click()
    expect(confirm).to_be_visible()
    frame = confirm.locator(".modal-content").bounding_box()
    footer = confirm.locator(".modal-footer")
    buttons = footer.get_by_role("button")
    assert buttons.count() >= 2
    for index in range(buttons.count()):
        button = buttons.nth(index)
        expect(button).to_be_visible()
        box = button.bounding_box()
        assert box["x"] >= frame["x"] - 1, (width, index, box, frame)
        assert box["x"] + box["width"] <= frame["x"] + frame["width"] + 1, (
            width,
            index,
            box,
            frame,
        )
    assert page.evaluate(OVERFLOW) <= 0
    assert page.console_errors == []


def test_filtering_the_parts_alone_leaves_a_clean_editor_that_closes_normally(page: Page, demo):
    person = pathologist("e2e_diagnosis_filter")
    case = many_part_case("E2E-DIAGNOSIS-FILTER", 11)
    give(case, person)

    sign_in(page, person.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    discard = page.locator("#vr-form-discard")

    def open_form():
        page.get_by_role("link", name="Add a diagnosis", exact=True).first.click()
        form = editor(page, f"Add a diagnosis to {case.number}")
        expect(form.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
        return form

    # Typing in the parts filter only: Cancel closes without the discard prompt.
    form = open_form()
    form.get_by_role("searchbox", name="Filter parts").fill("tissue 10")
    expect(form.get_by_role("checkbox")).to_have_count(1)
    form.get_by_role("link", name="Cancel", exact=True).click()
    expect(form).to_be_hidden()
    expect(discard).to_be_hidden()

    # Typing in the diagnosis itself still asks first.
    form = open_form()
    form.get_by_role("searchbox", name="Filter parts").fill("tissue 10")
    fill_diagnosis(form, "Typed and not saved.")
    form.get_by_role("link", name="Cancel", exact=True).click()
    expect(discard).to_be_visible()
    assert drafts_of(case).count() == 0
    assert page.console_errors == []


def test_remove_has_a_confirmation_page_when_scripts_are_disabled(page: Page, demo):
    person = pathologist("e2e_diagnosis_noscript")
    case = assigned_case("E2E-DIAGNOSIS-NOSCRIPT", person)
    saved = draft(case, person, "A", "Kept until confirmed.")
    case_url = f"/review/cases/{case.pk}/"
    remove_link = f"a[href='{case_url}diagnoses/{saved.pk}/remove/']"

    sign_in(page, person.username, PASSWORD)
    # With scripts, the same link opens the dialog on the case page.
    page.goto(case_url)
    page.locator(remove_link).click()
    expect(page.locator(f"#remove-diagnosis-{saved.pk}")).to_be_visible()
    expect(page).to_have_url(re.compile(rf"{re.escape(case_url)}$"))

    plain = page.context.browser.new_context(
        java_script_enabled=False,
        storage_state=page.context.storage_state(),
        base_url=page.url.split("/review/")[0],
        reduced_motion="reduce",
    )
    try:
        bare = plain.new_page()
        bare.set_default_timeout(10_000)
        bare.goto(case_url)
        bare.locator(remove_link).click()
        expect(bare).to_have_url(re.compile(r"/diagnoses/\d+/remove/$"))
        expect(bare.get_by_role("heading", name="Remove the diagnosis of part A?")).to_be_visible()
        saved.refresh_from_db()
        assert saved.removed_at is None
        bare.get_by_role("button", name="Remove the diagnosis of part A", exact=True).click()
        expect(bare).to_have_url(re.compile(rf"{re.escape(case_url)}$"))
        expect(bare.get_by_text("Diagnosis removed.")).to_be_visible()
    finally:
        plain.close()
    saved.refresh_from_db()
    assert saved.removed_at is not None
