"""Author, preview and publish synthetic template definitions through both form surfaces."""

import re
import secrets

import pytest
from conftest import NARROW, View
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import Locator, Page, expect
from test_keyboard_focus import assert_focus_ring

from catalog import report_templates as templates
from catalog import services
from catalog.models import CaseKind, ReportTemplate
from core.models import AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)

QUESTION = "Which pattern appears on the paper?"
DETAIL = "Describe the striped pattern."
SCOPE = "Demonstration paper cases (PAPER-E2E, revision 1)"


@pytest.fixture
def keeper():
    password = secrets.token_urlsafe(18)
    return make_user("paper-keeper", password, "supervisor"), password


@pytest.fixture
def case_type(keeper):
    return services.create_case_type(
        actor=keeper[0],
        code="PAPER-E2E",
        name="Demonstration paper cases",
        kind=CaseKind.SURGICAL,
        prefix="PJP",
    )


def route(action, *args):
    return reverse(f"catalog:report-template-{action}", args=args)


def button(scope, name):
    return scope.get_by_role("button", name=name, exact=True)


def editor(page: Page, action: str, title: str, *args) -> Locator:
    page.goto(route(action, *args))
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    return dialog


def post(control: Locator) -> None:
    """Wait for the submitted form's response and for an in-place redraw to settle."""
    page = control.page
    with page.expect_response(
        lambda response: response.request.method == "POST" and "/report-templates/" in response.url
    ) as response:
        control.press("Enter")
    reply = response.value
    assert reply.ok or reply.status == 302
    if reply.status == 200 and reply.request.headers.get("x-vr-form") == "1":
        expect(page.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")


def keyboard_choice(control: Locator, label: str, *, search: str = "") -> None:
    """Open the shared picker and move to the displayed label with the arrow keys."""
    control.press("ArrowDown")
    wrapper = control.locator("xpath=ancestor::div[contains(@class, 'ts-wrapper')]")
    if search:
        wrapper.get_by_role("textbox", name="Filter options").fill(search)
    options = wrapper.locator(".ts-dropdown").get_by_role("option")
    target = options.filter(has_text=re.compile(rf"^{re.escape(label)}$"))
    expect(target).to_be_visible()
    for _ in range(options.count()):
        if "active" in (target.get_attribute("class") or "").split():
            break
        control.page.keyboard.press("ArrowDown")
    expect(target).to_have_class(re.compile(r"\bactive\b"))
    control.page.keyboard.press("Enter")
    expect(control).to_be_focused()
    expect(wrapper.locator(".ts-control .item")).to_have_text(label)


def section(scope, number):
    return scope.get_by_role("group", name=f"Section {number}", exact=True)


def question(group, number):
    return group.get_by_role("group", name=f"Question {number}", exact=True)


def add_option(question_row, text, number):
    post(button(question_row, "Add option"))
    label = field(
        question_row.get_by_role("group", name=f"Option {number}", exact=True), "Option label"
    )
    expect(label).to_be_focused()
    label.fill(text)


def check_layout(page, viewport, dialog=None):
    widths = (360, 430) if viewport["width"] < 576 else (viewport["width"],)
    for width in widths:
        page.set_viewport_size({**viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        if dialog is not None:
            for surface in (dialog, dialog.locator("#vr-form-content")):
                assert surface.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    page.set_viewport_size(viewport)


def assert_definition(scope):
    preview = scope.get_by_role("region", name="Definition preview", exact=True)
    expect(preview.get_by_role("heading", level=3)).to_have_text(["1. Appearance", "2. Finishing"])
    expect(preview.get_by_text(QUESTION, exact=True)).to_have_count(2)
    expect(preview.get_by_text(DETAIL, exact=True)).to_be_visible()
    choices = preview.locator("ol > li").filter(has_text=QUESTION)
    expect(choices.nth(0)).to_contain_text("Multiple choices · Optional")
    expect(choices.nth(0).get_by_role("listitem")).to_have_text(["Stars", "Strípes"])
    expect(choices.nth(1)).to_contain_text("Single choice · Optional")
    expect(choices.nth(1).get_by_role("listitem")).to_have_text(["Stripes"])
    expect(preview.get_by_text("Text · Required", exact=True)).to_be_visible()
    expect(
        preview.get_by_text(
            f"Shown only if the answer to “{QUESTION}” (section 1, question 1) includes “Strípes”.",
            exact=True,
        )
    ).to_be_visible()


def test_keyboard_authoring_preview_and_publish(page: Page, view: View, keeper, case_type):
    actor, password = keeper
    procedure = services.create_procedure(actor=actor, code="PAPER-CUT", name="Paper cutting")
    sign_in(page, actor.username, password)
    dialog = editor(page, "create", "New report template")
    form = dialog.locator("#template-editor")
    name = field(form, "Template name")
    expect(name).to_be_focused()
    assert_focus_ring(button(form, "Preview"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    name.fill("Demonstration — Paper patterns")
    field(form, "Code").fill("KEY-PATTERN")
    field(form, "Protocol name").fill("Paper exercise")
    field(form, "Edition").fill("Second")

    keyboard_choice(field(form, "Case type"), SCOPE, search=case_type.code)
    post(button(form, "Add case type"))
    expect(button(form, f"Remove case type {SCOPE}")).to_be_visible()
    expect(field(form, "Case type")).to_be_focused()
    old_scope = "Paper cutting (PAPER-CUT, revision 1)"
    new_scope = "Paper trimming (PAPER-CUT, revision 2)"
    keyboard_choice(field(form, "Procedure"), old_scope, search=procedure.code)
    post(button(form, "Add procedure"))
    expect(button(form, f"Remove procedure {old_scope}")).to_be_visible()

    appearance = section(form, 1)
    field(appearance, "Section name").fill("Appearance")
    first = question(appearance, 1)
    field(first, "Question").fill(QUESTION)
    keyboard_choice(field(first, "Answer type"), "Single choice")
    add_option(first, "Stripes", 1)
    post(button(appearance, "Add question"))
    second = question(appearance, 2)
    expect(field(second, "Question")).to_be_focused()
    field(second, "Question").fill(QUESTION)
    keyboard_choice(field(second, "Answer type"), "Multiple choices")
    add_option(second, "Stripes", 1)
    add_option(second, "Stars", 2)
    add_option(second, "Dots", 3)

    post(button(form, "Add section"))
    finishing = section(form, 2)
    expect(field(finishing, "Section name")).to_be_focused()
    field(finishing, "Section name").fill("Finishing")
    dependent = question(finishing, 1)
    field(dependent, "Question").fill(DETAIL)
    keyboard_choice(field(dependent, "Answer type"), "Text")
    keyboard_choice(field(dependent, "When shown"), "Required")
    post(button(dependent, "Choose condition"))
    condition = field(dependent, "Show only if")
    expect(condition).to_be_focused()
    keyboard_choice(condition, f"Section 1, question 2 · {QUESTION} includes “Stripes”")
    post(button(second, "Remove option 3"))
    expect(
        field(second.get_by_role("group", name="Option 2", exact=True), "Option label")
    ).to_be_focused()
    expect(second.get_by_role("group", name="Option 3", exact=True)).to_have_count(0)
    field(second, "Question order").fill("5")
    stripes = second.get_by_role("group", name="Option 1", exact=True)
    stars = second.get_by_role("group", name="Option 2", exact=True)
    field(stripes, "Option label").fill("Strípes")
    field(stars, "Option order").fill("5")
    post(button(form, "Update order"))
    expect(button(form, "Update order")).to_be_focused()
    expect(field(first, "Question order")).to_have_value("5")
    expect(
        field(first.get_by_role("group", name="Option 1", exact=True), "Option label")
    ).to_have_value("Stars")
    expect(dependent.get_by_role("status")).to_contain_text(
        f"Section 1, question 1 · {QUESTION} includes “Strípes”"
    )
    check_layout(page, view.viewport, dialog)

    services.update_procedure(
        actor=actor,
        procedure_id=procedure.pk,
        expected_revision=procedure.revision,
        reason="Use the full name for the demonstration procedure.",
        name="Paper trimming",
    )
    post(button(form, "Preview"))
    expect(field(form, "Procedure")).to_be_focused()
    expect(dialog.get_by_role("heading", name="Unsaved preview")).to_have_count(0)
    expect(button(form, f"Remove procedure {old_scope}")).to_be_visible()
    post(button(form, f"Use current revision of {new_scope}"))
    expect(button(form, f"Remove procedure {new_scope}")).to_be_visible()
    expect(button(form, f"Remove procedure {old_scope}")).to_have_count(0)

    post(button(form, "Preview"))
    preview = dialog.get_by_role("region", name="Unsaved preview", exact=True)
    expect(preview.get_by_role("heading", name="Unsaved preview", exact=True)).to_be_focused()
    expect(preview).to_contain_text(new_scope)
    expect(preview).to_contain_text("Protocol name · Paper exercise")
    expect(preview).to_contain_text("Edition · Second")
    assert_definition(preview)
    assert not ReportTemplate.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="reporttemplate.").exists()
    preview.get_by_role("link", name="Back to editor", exact=True).first.press("Enter")
    expect(form.get_by_text("Template details", exact=True)).to_be_focused()
    expect(name).to_have_value("Demonstration — Paper patterns")
    check_layout(page, view.viewport, dialog)

    post(button(form, "Create report template"))
    saved = ReportTemplate.objects.get(code="KEY-PATTERN")
    expect(page).to_have_url(route("detail", saved.pk))
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Current version", exact=True)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text(new_scope)
    assert_definition(page.get_by_role("main"))
    check_layout(page, view.viewport)
    assert saved.revisions.count() == 1
    assert not page.console_errors


def test_stale_edit_retirement_and_explicit_restore(page: Page, keeper, case_type):
    actor, password = keeper
    original = templates.create_template(
        actor=actor,
        code="EDIT-FOLD",
        name="Demonstration — Folding guide",
        case_types={case_type.pk: case_type.revision},
        sections=[
            templates.Section("Folding", [templates.Item("Paper size", templates.Kind.TEXT, False)])
        ],
    )
    detail = route("detail", original.pk)
    sign_in(page, actor.username, password)
    stale = editor(page, "edit", "Edit report template", original.pk)
    stale_name = field(stale, "Template name")
    expect(stale_name).to_be_focused()
    stale_name.fill("Demonstration — My unsaved guide")
    field(stale, "Reason for change").fill("Update our folding guide title.")

    recent_name = "Demonstration — Folding instructions"
    second_tab = page.context.new_page()
    current = editor(second_tab, "edit", "Edit report template", original.pk)
    field(current, "Template name").fill(recent_name)
    field(current, "Reason for change").fill("Use the title from the paper exercise.")
    post(button(current, "Save changes"))
    expect(second_tab).to_have_url(detail)
    second_tab.close()

    post(button(stale, "Save changes"))
    expect(stale.get_by_text("Newer version available", exact=True)).to_be_visible()
    expect(stale_name).to_have_value("Demonstration — My unsaved guide")
    expect(field(stale, "Reason for change")).to_have_value("Update our folding guide title.")
    expect(button(stale, "Save changes")).to_have_count(0)
    expect(button(stale, "Preview")).to_have_count(0)
    expect(stale.get_by_role("link", name="current version in a new tab")).to_have_attribute(
        "href", re.compile(rf"{re.escape(detail)}$")
    )
    assert ReportTemplate.objects.get(pk=original.pk).name == recent_name
    assert original.revisions.count() == 2

    retire = editor(page, "retire", "Retire report template", original.pk)
    field(retire, "Reason for change").fill("Set aside the paper exercise for review.")
    post(button(retire, "Retire report template"))
    expect(page).to_have_url(detail)
    expect(page.get_by_text("Report template retired.", exact=True)).to_be_visible()
    assert not ReportTemplate.objects.get(pk=original.pk).is_active
    assert original.revisions.count() == 3

    restore = editor(page, "edit", "Restore report template", original.pk)
    expect(restore.get_by_text("Restore this template", exact=True)).to_be_visible()
    expect(field(restore, "Template name")).to_have_value(recent_name)
    expect(button(restore, "Save changes")).to_have_count(0)
    post(button(restore, "Preview"))
    expect(restore.get_by_role("heading", name="Unsaved preview", exact=True)).to_be_focused()
    assert original.revisions.count() == 3
    field(restore, "Reason for change").fill("Return the reviewed guide to the paper exercise.")
    post(button(restore, "Restore report template"))
    expect(page).to_have_url(detail)
    expect(page.get_by_text("Report template saved as version 4.", exact=True)).to_be_visible()
    assert ReportTemplate.objects.get(pk=original.pk).is_active
    assert list(
        original.revisions.order_by("sequence").values_list("data__is_active", flat=True)
    ) == [True, True, False, True]
    assert not page.console_errors


def test_native_phone_preserves_scope_across_pages_and_an_invalid_preview(
    browser, browser_context_args, keeper, case_type
):
    actor, password = keeper
    procedures = [
        services.create_procedure(actor=actor, code=f"PAPER-{n:02}", name=f"Paper fold {n:02}")
        for n in range(1, 23)
    ]
    options = {**browser_context_args, "viewport": NARROW, "color_scheme": "dark"}
    with browser.new_context(**options, java_script_enabled=False) as context:
        page = context.new_page()
        errors = []
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        sign_in(page, actor.username, password)
        page.goto(route("create"))
        expect(page.get_by_role("heading", level=1, name="New report template")).to_be_visible()
        expect(page.get_by_role("dialog")).to_have_count(0)
        form = page.locator("#template-editor")
        name = field(form, "Template name")
        name.fill("Demonstration — Native paper folds")
        field(form, "Code").fill("NATIVE-FOLDS")
        field(form, "Case type").select_option(label=SCOPE)
        post(button(form, "Add case type"))
        expect(button(form, f"Remove case type {SCOPE}")).to_be_visible()
        picker = form.get_by_role("group", name="Procedures", exact=True)
        select = field(picker, "Procedure")
        first = "Paper fold 01 (PAPER-01, revision 1)"
        last = "Paper fold 22 (PAPER-22, revision 1)"
        expect(picker.get_by_text("Page 1", exact=True)).to_be_visible()
        expect(select.locator("option").filter(has_text=last)).to_have_count(0)
        select.select_option(label=first)
        post(button(picker, "Next procedures"))
        expect(picker.get_by_text("Page 2", exact=True)).to_be_visible()
        expect(button(picker, f"Remove procedure {first}")).to_be_visible()
        expect(name).to_have_value("Demonstration — Native paper folds")
        select.select_option(label=last)
        post(button(picker, "Add procedure"))
        expect(button(picker, f"Remove procedure {last}")).to_be_visible()
        check_layout(page, NARROW)

        sheet = section(form, 1)
        field(sheet, "Section name").fill("Paper folds")
        row = question(sheet, 1)
        field(row, "Answer type").select_option(label="Text")
        post(button(form, "Preview"))
        prompt = field(row, "Question")
        expect(prompt).to_have_attribute("aria-invalid", "true")
        expect(prompt).to_be_focused()
        expect(page.get_by_role("heading", name="Unsaved preview", exact=True)).to_have_count(0)
        expect(button(picker, f"Remove procedure {first}")).to_be_visible()
        expect(button(picker, f"Remove procedure {last}")).to_be_visible()
        expect(field(sheet, "Section name")).to_have_value("Paper folds")
        assert not ReportTemplate.objects.exists()

        prompt.fill("Describe the fold.")
        post(button(form, "Preview"))
        preview = page.get_by_role("region", name="Unsaved preview", exact=True)
        expect(preview.get_by_role("heading", name="Unsaved preview")).to_be_focused()
        expect(preview).to_contain_text(first)
        expect(preview).to_contain_text(last)
        expect(preview).to_contain_text("Describe the fold.")
        check_layout(page, NARROW)
        assert not ReportTemplate.objects.exists()
        post(button(form, "Create report template"))
        saved = ReportTemplate.objects.get(code="NATIVE-FOLDS")
        expect(page).to_have_url(route("detail", saved.pk))
        definition = templates.frozen_template(templates.current_template(saved))
        assert [ref.id for ref in definition.case_types] == [case_type.pk]
        assert [ref.id for ref in definition.procedures] == [procedures[0].pk, procedures[-1].pk]
        assert not errors
