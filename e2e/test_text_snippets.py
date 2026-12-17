"""Reusable text is inserted as literal wording in authorized case editors."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import check as check_phone

from accounts.models import User
from cases.models import Case
from histology.models import Grossing
from reports.models import ReportVersion
from signout.models import Diagnosis
from snippets.models import Scope, Snippet, Target
from snippets.services import create_snippet, retire_snippet, update_snippet

pytestmark = pytest.mark.django_db(transaction=True)

INSERT = "Insert snippet in "
CODE = "/DEMO-NOTE"
GROSS = "Demonstration entry."
PROCEDURE_GROSS = "Demonstration entry for this part."
DIAGNOSIS = "Demonstration text."
MICROSCOPIC = "Demonstration description."
COMMENT = "Demonstration comment."


def case_number(sequence):
    return Case.objects.get(submitter_reference=f"DEMO-REQ-{sequence:03d}", is_demonstration=True)


def actor(role):
    return User.objects.get(username=f"demo_{role}")


def open_diagnosis(page):
    case = case_number(3)
    draft = Diagnosis.objects.get(case=case)
    page.goto(reverse("signout:case", args=[case.pk]))
    page.get_by_role("link", name="Change the diagnosis of part A", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("heading", level=2)).to_be_visible()
    return case, draft, dialog


def selection(control, start, end=None):
    control.evaluate(
        "(el, range) => { el.focus(); el.setSelectionRange(...range); }",
        [start, end if end is not None else start],
    )


def insert(scope, label, view):
    if view.phone:
        control = scope.get_by_role("button", name=INSERT + label, exact=True)
        control.scroll_into_view_if_needed()
        assert control.bounding_box()["height"] >= 44
        control.click()
    else:
        field(scope, label).press("Alt+Enter")


def test_insert_gross_with_caret_and_procedure_choices(page, sign_in_as, view):
    sign_in_as("pathologists_assistant")
    case = case_number(2)
    part = case.parts.get()
    page.goto(reverse("histology:gross", args=[case.pk, part.pk]))
    label = "Gross description"
    description = field(page, label)
    offered = page.locator("[data-snippet-code='DEMO-NOTE']")
    expect(offered).to_have_text(GROSS)
    expect(page.get_by_role("button", name=INSERT + label, exact=True)).to_be_visible()

    source = f"Before ({CODE.lower()}), after."
    description.fill(source)
    caret = source.index(CODE.lower()) + 5
    selection(description, caret)
    insert(page, label, view)
    expect(description).to_have_value(f"Before ({GROSS}), after.")
    expect(description).to_be_focused()
    assert description.evaluate("(el) => el.selectionStart") == len(f"Before ({GROSS}")
    assert not Grossing.objects.filter(part=part).exists()
    if view.phone:
        problems = []
        check_phone(page, "Gross snippet editor", problems)
        assert problems == []
    page.get_by_label("Not submitted (gross examination only)", exact=True).check()
    page.get_by_label("No, none is kept", exact=True).check()
    page.get_by_role("button", name="Save grossing", exact=True).click()
    expect(page.get_by_text("Part A grossed.", exact=True)).to_be_visible()
    assert Grossing.objects.get(part=part).description == f"Before ({GROSS}), after."
    expect(page.locator("[data-snippet-code]")).to_have_count(0)

    existing = case_number(1)
    corrected_part = existing.parts.get(designator="A")
    page.goto(reverse("histology:correct", args=[existing.pk, corrected_part.pk]))
    expect(page.locator("[data-snippet-code='DEMO-NOTE']")).to_have_text(PROCEDURE_GROSS)
    assert page.console_errors == []


def test_each_diagnosis_field_inserts_its_own_wording(page, sign_in_as, view):
    sign_in_as("pathologist")
    case, draft, dialog = open_diagnosis(page)
    initial_revision = draft.revision
    expected = {"Diagnosis": DIAGNOSIS, "Microscopic description": MICROSCOPIC, "Comment": COMMENT}
    for label, wording in expected.items():
        input_ = field(dialog, label)
        input_.fill(f"Before\n{CODE}! After")
        offset = len("Before\n")
        selection(input_, offset, offset + len(CODE))
        insert(dialog, label, view)
        expect(input_).to_have_value(f"Before\n{wording}! After")
        expect(input_).to_be_focused()

    draft.refresh_from_db()
    assert draft.revision == initial_revision
    save = dialog.get_by_role("button", name="Save the diagnosis", exact=True)
    field(dialog, "Diagnosis").fill("")
    save.click()
    expect(dialog.get_by_text("This field is required.", exact=True).first).to_be_visible()
    expect(field(dialog, "Microscopic description")).to_have_value(f"Before\n{MICROSCOPIC}! After")
    input_ = field(dialog, "Diagnosis")
    expect(input_).to_be_focused()
    input_.fill(CODE)
    insert(dialog, "Diagnosis", view)
    expect(input_).to_have_value(DIAGNOSIS)
    save.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("[data-snippet-code]")).to_have_count(0)
    draft.refresh_from_db()
    assert (draft.text, draft.microscopic, draft.comment) == (
        DIAGNOSIS,
        f"Before\n{MICROSCOPIC}! After",
        f"Before\n{COMMENT}! After",
    )
    assert draft.revision == initial_revision + 1
    assert page.url.endswith(reverse("signout:case", args=[case.pk]))
    assert page.console_errors == []


def test_unknown_long_and_composing_codes_keep_input(page, sign_in_as):
    sign_in_as("pathologists_assistant")
    case = case_number(2)
    page.goto(reverse("histology:gross", args=[case.pk, case.parts.get().pk]))
    description = field(page, "Gross description")
    expect(description).to_have_attribute("aria-keyshortcuts", "Alt+Enter")
    status = page.locator("[data-snippet-status]")
    for text, caret, message in (
        ("/UNKNOWN", len("/UNKNOWN"), "unavailable"),
        (f"example{CODE}/path", len(f"example{CODE}"), "Place the cursor"),
        ("g" * (10000 - len(CODE) - 1) + f" {CODE}", 10000, "character limit"),
    ):
        description.fill(text)
        selection(description, caret)
        description.press("Alt+Enter")
        expect(description).to_have_value(text)
        expect(status).to_contain_text(message)
        assert description.evaluate("(el) => el.selectionStart") == caret

    description.fill(CODE)
    description.dispatch_event("compositionstart")
    description.dispatch_event("keydown", {"key": "Enter", "altKey": True, "isComposing": True})
    expect(description).to_have_value(CODE)
    description.dispatch_event("compositionend")
    description.press("Enter")
    expect(description).to_have_value(CODE + "\n")
    selection(description, len(CODE))
    description.press("Alt+Enter")
    expect(description).to_have_value(GROSS + "\n")

    snippet = Snippet.objects.get(target=Target.GROSS, procedure__isnull=True)
    supervisor = actor("supervisor")
    update_snippet(
        supervisor,
        snippet_id=snippet.pk,
        expected_revision=1,
        text="Updated demonstration entry.",
        reason="Clarified wording.",
    )
    expect(page.locator("[data-snippet-code='DEMO-NOTE']")).to_have_text(GROSS)
    page.reload()
    expect(page.locator("[data-snippet-code='DEMO-NOTE']")).to_have_text(
        "Updated demonstration entry."
    )
    retire_snippet(supervisor, snippet_id=snippet.pk, expected_revision=2, reason="End of use.")
    page.reload()
    expect(page.get_by_text("No snippets are available for this field.")).to_be_visible()
    expect(page.get_by_role("button", name=INSERT + "Gross description")).to_have_count(0)


def test_narrative_displays_copyable_wording_without_javascript(
    browser, browser_context_args, demo
):
    text = "Plain  text.\n\nSecond line with <literal> punctuation."
    create_snippet(
        actor("pathologist"), scope=Scope.PERSONAL, target=Target.DIAGNOSIS, code="COPY", text=text
    )
    context = browser.new_context(**browser_context_args, java_script_enabled=False)
    try:
        page = context.new_page()
        sign_in(page, "demo_pathologist", demo.password)
        case = case_number(3)
        draft = Diagnosis.objects.get(case=case)
        page.goto(reverse("signout:diagnosis-edit", args=[case.pk, draft.pk]))
        expect(page.locator("#vr-form-dialog")).to_be_hidden()
        expect(page.get_by_role("button", name=INSERT + "Diagnosis", exact=True)).to_have_count(0)
        page.get_by_text("Available snippets for Diagnosis", exact=True).click()
        choice = page.locator("[data-snippet-code='COPY']")
        expect(choice).to_be_visible()
        assert choice.inner_text() == text
        field(page, "Diagnosis").fill(choice.inner_text())
        page.get_by_role("button", name="Save the diagnosis", exact=True).click()
        draft.refresh_from_db()
        assert draft.text == text
    finally:
        context.close()


def test_lost_pathologist_role_redraw_has_typing_but_no_snippets(page, sign_in_as):
    from django.contrib.auth.models import Group

    account = actor("pathologist")
    account.groups.add(Group.objects.get(name="supervisor"))
    sign_in_as("pathologist")
    _, draft, dialog = open_diagnosis(page)
    content = "Editing text preserved."
    field(dialog, "Diagnosis").fill(content)
    account.groups.remove(Group.objects.get(name="pathologist"))
    dialog.get_by_role("button", name="Save the diagnosis", exact=True).click()
    expect(field(dialog, "Diagnosis")).to_have_value(content)
    expect(dialog.get_by_role("button", name="Save the diagnosis", exact=True)).to_have_count(0)
    expect(dialog.locator("[data-snippet-code]")).to_have_count(0)
    expect(dialog.get_by_text("Available snippets", exact=False)).to_have_count(0)
    draft.refresh_from_db()
    assert draft.text != content


def test_editing_and_retiring_text_cannot_rewrite_signed_wording(page, demo, sign_in_as):
    pathologist = actor("pathologist")
    snippet = Snippet.objects.get(owner=pathologist, target=Target.DIAGNOSIS)
    sign_in_as("pathologist")
    case, draft, dialog = open_diagnosis(page)
    input_ = field(dialog, "Diagnosis")
    input_.fill(CODE)
    input_.press("Alt+Enter")
    expect(input_).to_have_value(DIAGNOSIS)
    dialog.get_by_role("button", name="Save the diagnosis", exact=True).click()
    expect(dialog).to_be_hidden()

    page.locator(".vr-page-actions").get_by_role("link", name="Sign out", exact=True).click()
    field(page, "Your password").fill(demo.password)
    page.locator("form.vr-form").get_by_role("button", name="Sign out", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"{case.number}-R1")).to_be_visible()
    version = ReportVersion.objects.with_content().get()
    assert DIAGNOSIS in version.content
    revision = update_snippet(
        pathologist,
        snippet_id=snippet.pk,
        expected_revision=1,
        text="New example wording.",
        reason="Editorial change.",
    )
    retire_snippet(
        pathologist, snippet_id=snippet.pk, expected_revision=revision.sequence, reason="Retired."
    )
    draft.refresh_from_db()
    assert draft.text == DIAGNOSIS
    assert ReportVersion.objects.with_content().get(pk=version.pk).content == version.content


@pytest.mark.parametrize(
    ("width", "theme"),
    [(1366, "light"), (390, "dark")],
    ids=["desktop-light", "phone-dark"],
)
def test_manage_shared_snippet_from_navigation(page, sign_in_as, width, theme):
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    sign_in_as("supervisor")
    if width < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
    page.get_by_role("link", name="Text snippets", exact=True).click()
    expect(page.get_by_role("heading", name="Text snippets", level=1)).to_be_visible()
    if width < 576:
        for procedure in ("Any procedure", "Punch biopsy (PUNCH)"):
            choice = page.get_by_role(
                "link", name=f"/DEMO-NOTE, Gross description, Shared, {procedure}", exact=True
            )
            expect(choice).to_be_visible()
            cells = choice.locator("xpath=ancestor::tr").get_by_role("cell")
            expect(cells.filter(has_text=procedure)).to_be_visible()
        problems = []
        check_phone(page, "Text snippets with procedure labels", problems)
        assert problems == []
        choice.click()
        expect(page.get_by_role("heading", name="/DEMO-NOTE", level=1)).to_be_visible()
        expect(page.get_by_text(PROCEDURE_GROSS, exact=True).first).to_be_visible()
        page.get_by_role("navigation", name="Breadcrumb").get_by_role(
            "link", name="Text snippets", exact=True
        ).click()
    page.get_by_role("link", name="New snippet", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("heading", name="New snippet", level=2)).to_be_visible()
    pick(field(dialog, "Scope"), label="Shared")
    pick(field(dialog, "Narrative field"), label="Comment")
    field(dialog, "Code").fill("house-note")
    field(dialog, "Snippet text").fill("Original administrative wording.")
    dialog.get_by_role("button", name="Create snippet", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1, name="/HOUSE-NOTE")).to_be_visible()

    page.get_by_role("link", name="Edit snippet", exact=True).click()
    field(dialog, "Snippet text").fill("Revised administrative wording.")
    field(dialog, "Reason for change").fill("Clarified wording.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(dialog).to_be_hidden()
    history = page.get_by_role("region", name="History")
    expect(history).to_contain_text("Original administrative wording.")
    expect(history).to_contain_text("Revised administrative wording.")

    page.get_by_role("link", name="Retire snippet", exact=True).click()
    field(dialog, "Reason for retirement").fill("End of use.")
    dialog.get_by_role("button", name="Retire snippet", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(history).to_contain_text("End of use.")
    expect(page.get_by_role("link", name="Edit snippet", exact=True)).to_have_count(0)
    assert Snippet.objects.get(code="HOUSE-NOTE").revisions.count() == 3
    assert page.console_errors == []


@pytest.mark.parametrize("unavailable", ["scope", "procedure"])
def test_creation_does_not_replace_an_unavailable_choice_on_retry(page, sign_in_as, unavailable):
    from django.contrib.auth.models import Group

    from catalog.models import Procedure
    from catalog.services import update_procedure

    account = actor("pathologist")
    account.groups.add(Group.objects.get(name="supervisor"))
    sign_in_as("pathologist")
    page.goto(reverse("snippets:list"))
    page.get_by_role("link", name="New snippet", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_role("heading", name="New snippet", level=2)).to_be_visible()
    pick(field(dialog, "Scope"), label="Personal" if unavailable == "scope" else "Shared")
    pick(
        field(dialog, "Narrative field"),
        label="Comment" if unavailable == "scope" else "Gross description",
    )
    field(dialog, "Code").fill("retry-note")
    text = "Wording awaiting review."
    field(dialog, "Snippet text").fill(text)
    if unavailable == "scope":
        account.groups.remove(Group.objects.get(name="pathologist"))
        label, error = "Scope", "That scope is unavailable."
    else:
        procedure = Procedure.objects.get(code="PUNCH")
        pick(field(dialog, "Procedure"), label=procedure.name)
        update_procedure(
            actor=account,
            procedure_id=procedure.pk,
            expected_revision=procedure.revision,
            name=procedure.name,
            is_active=False,
            reason="Synthetic retirement.",
        )
        label, error = "Procedure", "That procedure is unavailable."

    save = dialog.get_by_role("button", name="Create snippet", exact=True)
    save.click()
    expect(dialog.get_by_text(error, exact=False).first).to_be_visible()
    expect(field(dialog, "Snippet text")).to_have_value(text)
    expect(native_select(field(dialog, label))).to_have_value("")
    save.click()
    expect(
        dialog.get_by_text(
            "Choose a scope."
            if unavailable == "scope"
            else "Choose a procedure or select Any procedure.",
            exact=True,
        ).first
    ).to_be_visible()
    expect(native_select(field(dialog, label))).to_have_value("")
    assert not Snippet.objects.filter(code="RETRY-NOTE").exists()

    pick(field(dialog, label), label="Shared" if unavailable == "scope" else "Any procedure")
    save.click()
    expect(dialog).to_be_hidden()
    snippet = Snippet.objects.get(code="RETRY-NOTE")
    assert snippet.owner_id is None and snippet.procedure_id is None
    assert snippet.revisions.get().text == text


def test_creation_requires_a_narrative_field_in_the_browser(page, sign_in_as):
    sign_in_as("supervisor")
    page.goto(reverse("snippets:list"))
    page.get_by_role("link", name="New snippet", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Scope"), label="Shared")
    field(dialog, "Code").fill("choose-field")
    field(dialog, "Snippet text").fill("Review before saving.")
    save = dialog.get_by_role("button", name="Create snippet", exact=True)
    save.click()
    expect(field(dialog, "Narrative field")).to_have_attribute("aria-invalid", "true")
    expect(native_select(field(dialog, "Narrative field"))).to_have_value("")
    expect(field(dialog, "Snippet text")).to_have_value("Review before saving.")
    assert not Snippet.objects.filter(code="CHOOSE-FIELD").exists()
