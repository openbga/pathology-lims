"""Exercise the whole server redraw loop with the identities the editor actually issued."""

from dataclasses import replace
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from catalog import report_templates as templates
from catalog import services
from catalog.models import Procedure, ReportTemplate
from catalog.report_templates import Condition, Item, Kind, Option, Section
from core.models import AuditEvent

from .conftest import KEEPERS, READ_ONLY
from .test_report_template_services import edit, fields, latest, retire

pytestmark = pytest.mark.django_db


def url(page, *args, **query):
    return reverse(f"catalog:report-template-{page}", args=args, query=query)


@pytest.fixture
def starter(keeper, surgical, punch):
    return templates.create_template(
        actor=keeper,
        **fields(
            surgical,
            name="Demonstration — Fold",
            code="FOLD",
            protocol_name="Paper guide",
            procedures={punch.pk: punch.revision},
        ),
    )


@pytest.fixture
def signed_in(client, keeper):
    client.force_login(keeper)
    return client


def posted(page):
    assert page.status_code == 200
    form = page.context["form"]
    return {name: form[name].value() or "" for name in form.fields}


def main_content(page):
    return page.content.decode().split("<main", 1)[1].split("</main>", 1)[0]


def submit(client, page, command=None, **changes):
    values = posted(page)
    if command:
        values["command"] = command
    return client.post(page.wsgi_request.get_full_path(), {**values, **changes})


def choice(page, name, ref):
    return next(
        value
        for value, text in page.context["form"].fields[name].choices
        if f"({ref.code}, revision {ref.revision})" in text
    )


def assert_redraw(page, *, focus=None):
    assert page.status_code == 200
    form = page.context["form"]
    assert not form.errors, form.errors
    if focus:
        assert page.context["focus_id"].startswith(f"id_{focus}")
    return form.sections


def test_create_from_empty_editor_through_redraws_and_preview(signed_in, keeper, surgical, punch):
    client = signed_in
    start = client.get(url("create"))
    assert not start.context["focus_id"]
    assert b'data-vr-form-size="xl"' in start.content
    (section,) = assert_redraw(start)
    (question,) = section.items
    page = submit(
        client,
        start,
        f"add-option:{question.key}",
        name="Demonstration — Paper",
        code=" fold ",
        protocol_name="Paper guide",
        edition="2026",
        case_types=choice(start, "case_types", surgical),
        procedures=choice(start, "procedures", punch),
        **{
            section.name.name: "Appearance",
            question.question.name: "Colour",
            question.kind.name: "single",
            question.answer.name: "required",
        },
    )
    (first,) = assert_redraw(page, focus="option_")[0].items[0].options
    page = submit(client, page, f"add-option:{question.key}", **{first.label.name: "Blue"})
    second = assert_redraw(page, focus="option_")[0].items[0].options[1]
    page = submit(
        client, page, "add-section", **{second.label.name: "Gold", second.order.name: "5"}
    )
    appearance, details = assert_redraw(page, focus="section_")
    assert [o.label.value() for o in appearance.items[0].options] == ["Gold", "Blue"]
    (number,) = details.items
    page = submit(
        client,
        page,
        f"choose-condition:{number.key}",
        **{
            details.name.name: "Details",
            number.question.name: "Width",
            number.kind.name: "number",
            number.unit.name: "cm",
        },
    )
    last = assert_redraw(page, focus="condition")[-1].items[0]
    assert (
        dict(last.condition.field.choices)[first.key] == "Section 1, question 1 · Colour is “Blue”"
    )
    page = submit(client, page, "preview", condition=first.key)
    assert_redraw(page)
    assert not ReportTemplate.objects.exists()
    assert not AuditEvent.objects.filter(object_type="catalog.reporttemplate").exists()
    preview = page.context["preview"]
    assert page.context["focus_id"] == "preview-heading"
    summary = (
        "<strong>At last refresh</strong> · <span>Section 1, question 1 · Colour is “Blue”</span>"
    )
    assert summary in page.content.decode()
    assert b"select Refresh conditions to check the full wording" in page.content
    assert b"Unsaved preview" in page.content
    assert (
        "Shown only if the answer to “Colour” (section 1, question 1) is “Blue”."
        in page.content.decode()
    )
    assert preview.case_types[0].id == surgical.pk
    assert preview.procedures[0].id == punch.pk
    assert preview.sections[0].items[0].required
    saved = submit(client, page, "save")
    template = ReportTemplate.objects.get()
    assert saved.status_code == 302 and saved.url == url("detail", template.pk)
    assert template.code == "FOLD" and template.revision == 1 and template.is_active
    revision = templates.current_template(template)
    assert revision.created_by == revision.audit_event.actor == keeper
    assert revision.audit_event.action == "reporttemplate.created"
    definition = templates.frozen_template(revision)
    source = definition.sections[0].items[0]
    target = definition.sections[1].items[0]
    assert not source.key.startswith("new-")
    assert [option.label for option in source.options] == ["Gold", "Blue"]
    assert target.condition == Condition(source.key, source.options[1].key)
    assert target.unit == "cm" and not target.required


def test_edit_retire_and_restore(signed_in, starter):
    client = signed_in
    path = url("edit", starter.pk)
    original = latest(starter)
    page = client.get(path)
    assert not page.context["focus_id"]
    assert b"Save changes" in page.content
    assert b'name="code"' not in page.content
    preview = submit(client, page, "preview", name="Fold revised")
    assert_redraw(preview)
    assert preview.context["preview"].name == "Fold revised"
    missing = submit(client, preview, "save")
    assert "reason" in missing.context["form"].errors
    assert not missing.context["form"].stale
    main = main_content(missing)
    assert "Newer version available" not in main
    assert 'value="save"' in main
    assert posted(missing)["name"] == "Fold revised"
    saved = submit(client, missing, "save", reason="Revised wording")
    assert saved.status_code == 302
    starter.refresh_from_db()
    assert starter.revision == 2
    assert latest(starter) == replace(original, name="Fold revised")
    page = client.get(url("retire", starter.pk))
    assert b'name="reason"' in page.content
    assert b'data-vr-form-size="lg"' in page.content
    missing = submit(client, page)
    assert "reason" in missing.context["form"].errors
    assert submit(client, missing, reason="Archive paper").status_code == 302
    starter.refresh_from_db()
    assert not starter.is_active and starter.revision == 3
    page = client.get(path)
    assert b"Restore report template" in page.content
    assert b'value="restore"' in page.content
    wrong = submit(client, page, "save", reason="Deliberate return")
    assert wrong.context["form"].non_field_errors()
    assert posted(wrong)["reason"] == "Deliberate return"
    saved = submit(client, wrong, "restore")
    assert saved.status_code == 302
    starter.refresh_from_db()
    assert starter.is_active and starter.revision == 4
    assert latest(starter) == replace(original, name="Fold revised")
    assert list(starter.revisions.order_by("sequence").values_list("reason", flat=True)) == [
        "",
        "Revised wording",
        "Archive paper",
        "Deliberate return",
    ]


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_editing_routes_require_a_keeper(client, make_user, starter, role):
    client.force_login(make_user(f"editor-{role}", role))
    for path in (url("create"), url("edit", starter.pk), url("retire", starter.pk)):
        if role in KEEPERS:
            page = client.get(path, headers={"X-VR-Form": "1"})
            assert page.status_code == 200
            assert "no-store" in page.headers["Cache-Control"]
            assert b"data-vr-form-page" in page.content
            assert b"<main" not in page.content
            assert client.put(path).status_code == 405
        else:
            assert client.get(path).status_code == 403
            assert client.post(path, {"command": "preview"}).status_code == 403


def test_unauthorized_and_role_loss_recheck_all_posts(
    client, keeper, make_user, portal_user, starter
):
    routes = [url("create"), url("edit", starter.pk), url("retire", starter.pk)]
    for path in routes:
        assert client.get(path).status_code == 302
    for outsider in (portal_user, make_user("no-roles", is_staff=True, is_superuser=True)):
        client.force_login(outsider)
        for path in routes:
            assert client.get(path).status_code == 403
            assert client.post(path).status_code == 403
    client.force_login(keeper)
    create, edit_page, retire_page = (client.get(path) for path in routes)
    keeper.groups.set([Group.objects.get_or_create(name="billing")[0]])
    for page in (create, edit_page):
        for action in ("preview", "add-section", "save", "restore", "find-case_types"):
            assert submit(client, page, action, reason="Lost role").status_code == 403
        assert remote(client, page, "case_types").status_code == 403
    assert submit(client, retire_page, reason="Lost role").status_code == 403
    assert starter.revisions.count() == 1


def assert_stale_guidance(response):
    message = "This report template changed. Your changes were not saved."
    assert response.context["form"].non_field_errors() == [message]
    main = main_content(response)
    assert 'role="alert"' in main and message in main
    assert "reload" not in strip_tags(main).lower()
    assert "Newer version available" in main
    detail = response.context["detail_url"]
    assert (
        f'<a href="{detail}" target="_blank" rel="noopener">current version in a new tab</a>'
        in main
    )
    if "edition" in response.context["form"].fields:
        assert "Keep this page open" in main
    for action in ("save", "restore", "preview"):
        assert f'value="{action}"' not in main
    assert ">Retire report template</button>" not in main


def test_reviewed_version_cannot_be_rebound_after_redraw_or_restore(signed_in, keeper, starter):
    client = signed_in
    page = client.get(url("edit", starter.pk))
    retirement = client.get(url("retire", starter.pk))
    newer = edit(keeper, starter, name="Latest paper design")
    stale = submit(
        client, page, "add-section", name="Unpublished copy", edition="B", reason="New shape"
    )
    for command in ("refresh", "preview", "save"):
        assert "changed" in str(stale.context["form"].non_field_errors())
        assert not stale.context["preview"]
        assert b'value="save"' not in stale.content
        assert stale.context["form"].version == 1
        assert posted(stale)["name"] == "Unpublished copy"
        assert posted(stale)["reason"] == "New shape"
        assert posted(stale)["edition"] == "B"
        assert_stale_guidance(stale)
        stale = submit(client, stale, command)
    assert_stale_guidance(stale)
    rejected = submit(client, retirement, reason="Late retirement")
    assert rejected.context["form"].stale
    assert_stale_guidance(rejected)
    assert starter.name.encode() in rejected.content
    assert newer.name.encode() not in rejected.content
    assert posted(rejected)["reason"] == "Late retirement"
    assert submit(client, rejected).status_code == 200
    assert starter.revisions.count() == 2
    retired = retire(keeper, newer)
    restore_page = client.get(url("edit", retired.pk))
    restored = edit(keeper, retired, name="Restored elsewhere")
    stale = submit(client, restore_page, "restore", reason="Late restoration")
    assert stale.context["form"].stale and stale.context["form"].restoring
    assert_stale_guidance(stale)
    assert posted(stale)["reason"] == "Late restoration"
    assert submit(client, stale, "save").status_code == 200
    restored.refresh_from_db()
    assert restored.name == "Restored elsewhere" and restored.revision == 4


def test_missing_duplicate_and_unissued_rows_never_publish(
    signed_in, starter, keeper, make_user, surgical
):
    client = signed_in
    path = url("edit", starter.pk)
    page = client.get(path)
    values = {**posted(page), "name": "Unsaved", "reason": "Change paper", "command": "save"}
    row = page.context["form"].sections[0].items[0]
    for missing in (
        "review",
        row.unit.name,
        row.answer.name,
        row.options[0].label.name,
        row.order.name,
    ):
        partial = values.copy()
        partial.pop(missing)
        assert client.post(path, partial).status_code == 400
    for extra in (
        {"review": values["review"] + "bad"},
        {"command": ["refresh", "save"]},
        {row.question.name: ["Colour", "Other"]},
        {"option_new-not-issued": "Extra"},
        {"code": "CHANGE"},
        {"case_types": ["1", "2"]},
    ):
        assert client.post(path, {**values, **extra}).status_code == 400
    other = templates.create_template(actor=keeper, **fields(surgical, code="OTHER"))
    assert client.post(url("edit", other.pk), values).status_code == 400
    assert (
        client.post(
            url("retire", starter.pk), {"review": values["review"], "reason": "No"}
        ).status_code
        == 400
    )
    assert client.post(url("create"), values).status_code == 400
    client.force_login(make_user("second-editor", "admin"))
    assert client.post(path, values).status_code == 400
    assert starter.revisions.count() == other.revisions.count() == 1


def test_removed_choice_stays_unavailable_until_explicitly_resolved(signed_in, starter):
    client = signed_in
    page = client.get(url("edit", starter.pk))
    appearance, details = assert_redraw(page)
    colour, shapes = appearance.items
    amber = colour.options[1]
    page = submit(client, page, f"remove-option:{amber.key}", reason="Retire this colour")
    assert shapes.question.name in page.context["form"].errors
    assert "Unavailable · Section 1, question 1 · Colour is “Amber”" in page.content.decode()
    for command in (f"choose-condition:{shapes.key}", "refresh", "preview", "save"):
        page = submit(client, page, command)
        form = page.context["form"]
        assert form.errors["condition"]
        assert posted(page)["condition"] == amber.key
        assert f"option_{amber.key}" not in posted(page)
        assert dict(form.fields["condition"].choices)[amber.key] == (
            "Unavailable · Section 1, question 1 · Colour is “Amber”"
        )
        assert posted(page)["reason"] == "Retire this colour"
        assert not page.context["preview"]
        assert starter.revisions.count() == 1
    assert submit(client, page, "save", condition=details.items[0].key).status_code == 400
    saved = submit(client, page, "save", condition="always")
    assert saved.status_code == 302
    appearance, details = latest(starter).sections
    assert len(appearance.items[0].options) == 1
    assert appearance.items[1].condition is None
    assert details.items[0].condition.item_key == shapes.key


def test_reorder_and_kind_changes_do_not_detach_rules(signed_in, starter):
    client = signed_in
    page = client.get(url("edit", starter.pk))
    appearance, details = assert_redraw(page)
    colour, shapes = appearance.items
    amber = colour.options[1]
    page = submit(client, page, f"choose-condition:{shapes.key}")
    page = submit(client, page, "refresh", **{colour.order.name: "25"})
    assert "condition" in page.context["form"].errors
    assert posted(page)["condition"] == amber.key
    page = submit(
        client,
        page,
        "preview",
        **{colour.order.name: "10", colour.kind.name: "date", shapes.question.name: "Folded shape"},
    )
    assert "condition" in page.context["form"].errors
    assert posted(page)[amber.label.name] == "Amber"
    page = submit(
        client,
        page,
        "refresh",
        **{
            colour.kind.name: "multiple",
            amber.order.name: "5",
            amber.label.name: "Orange",
            colour.question.name: "Paper colours",
            details.items[2].order.name: "5",
        },
    )
    sections = assert_redraw(page)
    assert sections[1].items[0].key == details.items[2].key
    assert sections[0].items[0].options[0].key == amber.key
    assert dict(page.context["form"].fields["condition"].choices)[amber.key] == (
        "Section 1, question 1 · Paper colours includes “Orange”"
    )
    assert submit(client, page, "save", reason="Allow more than one colour").status_code == 302
    new = latest(starter)
    changed, dependent = new.sections[0].items
    assert changed.key != colour.key and changed.options[0].key != amber.key
    assert dependent.key == shapes.key and dependent.question == "Folded shape"
    assert dependent.condition == Condition(changed.key, changed.options[0].key)
    assert new.sections[1].items[0].key == details.items[2].key


def test_order_fields_and_nested_domain_errors_keep_other_rows(signed_in, starter):
    client = signed_in
    page = client.get(url("edit", starter.pk))
    appearance, details = assert_redraw(page)
    colour, shapes = appearance.items
    option = colour.options[1]
    invalid = {details.order.name: "10", shapes.order.name: "0", option.order.name: "4.5"}
    page = submit(client, page, "save", **invalid, reason="Different positions")
    assert set(invalid) <= page.context["form"].errors.keys()
    for key, value in invalid.items():
        assert posted(page)[key] == value
    page = submit(
        client,
        page,
        "preview",
        **{
            details.order.name: "30",
            shapes.order.name: "40",
            option.order.name: "18",
            option.label.name: "bLUE",
        },
    )
    assert "only once" in page.context["form"].errors[option.label.name][0]
    assert posted(page)["reason"] == "Different positions"
    first_number = details.items[0]
    page = submit(client, page, "save", **{option.label.name: "Amber", first_number.unit.name: ""})
    assert first_number.unit.name in page.context["form"].errors
    page = submit(client, page, "save", **{first_number.unit.name: "cm", shapes.unit.name: "cm"})
    assert shapes.unit.name in page.context["form"].errors
    assert starter.revisions.count() == 1
    assert submit(client, page, "save", **{shapes.unit.name: ""}).context["form"].non_field_errors()


def test_duplicate_code_and_unknown_input_preserve_definition(signed_in, starter, surgical):
    client = signed_in
    page = client.get(url("create"))
    (section,) = assert_redraw(page)
    (item,) = section.items
    page = submit(
        client,
        page,
        "save",
        code="fold",
        name="Demonstration — shape",
        case_types=choice(page, "case_types", surgical),
        **{section.name.name: "Sheet", item.question.name: "Material", item.kind.name: "text"},
    )
    assert "code" in page.context["form"].errors
    assert posted(page)[item.question.name] == "Material"
    assert page.context["form"].state["case_types"][0]["id"] == surgical.pk
    unknown = submit(client, page, "save-partial", code="FOLD-DIAGRAM")
    assert unknown.context["form"].non_field_errors()
    assert ReportTemplate.objects.count() == 1
    assert submit(client, unknown, "save").status_code == 302


def remote(client, editor_page, name, **values):
    field = editor_page.context["form"].fields[name]
    return client.post(
        reverse("lookup", args=[field.widget.lookup]),
        {
            **field.widget.lookup_body,
            **values,
        },
    )


def test_pickers_page_search_and_only_use_an_offered_revision(
    signed_in, keeper, make_user, surgical, punch
):
    client = signed_in
    rows = Procedure.objects.bulk_create(
        [Procedure(code=f"SHEET-{n:03d}", name=f"Demonstration paper {n:03d}") for n in range(55)]
    )
    Procedure.objects.create(code="MISSING", name="Demonstration paper hidden", is_active=False)
    start = client.get(url("create"))
    options = start.context["form"].fields["procedures"].choices
    assert len(options) == 21
    assert b"Next procedures" in start.content and rows[41].code.encode() not in start.content
    page = submit(client, start, "page-procedures:2", name="Keep my work")
    assert len(page.context["form"].fields["procedures"].choices) == 21
    assert b"Previous procedures" in page.content
    assert posted(page)["name"] == "Keep my work"
    found = submit(client, page, "find-procedures", search_procedures=rows[41].code)
    token = choice(found, "procedures", rows[41])
    assert len(found.context["form"].fields["procedures"].choices) == 2
    reply = remote(client, start, "procedures", q="Demonstration paper", page=3)
    assert reply.status_code == 200
    assert not reply.json()["more"] and len(reply.json()["results"]) == 15
    assert (
        next(row["value"] for row in reply.json()["results"] if rows[41].code in row["text"])
        == token
    )
    assert remote(client, start, "procedures", q="missing").json()["results"] == []
    selected = submit(client, start, "add-procedures", procedures=token)
    assert_redraw(selected, focus="procedures")
    assert selected.context["form"].state["procedures"][0]["id"] == rows[41].pk
    duplicate = submit(client, selected, "add-procedures", procedures=token)
    assert "already selected" in duplicate.context["form"].errors["procedures"][0]
    assert len(duplicate.context["form"].state["procedures"]) == 1
    for value in (str(rows[41].pk), token + "x", choice(start, "case_types", surgical)):
        invalid = submit(client, start, "add-procedures", procedures=value)
        assert invalid.context["form"].errors["procedures"]
        assert not invalid.context["form"].state["procedures"]
    assert remote(client, start, "case_types", review="").status_code == 403
    assert client.get(reverse("lookup", args=["template-case-types"])).status_code == 405
    client.force_login(make_user("another-keeper", "supervisor"))
    assert remote(client, start, "procedures").status_code == 403
    own_page = client.get(url("create"))
    assert (
        submit(client, own_page, "add-procedures", procedures=token)
        .context["form"]
        .errors["procedures"]
    )


def test_changed_scope_needs_an_explicit_review_on_every_revision(
    signed_in, keeper, surgical, punch, starter
):
    client = signed_in
    edit_page = client.get(url("edit", starter.pk))
    old_case_type = remote(client, edit_page, "case_types").json()["results"][0]["value"]
    renamed = services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=surgical.revision,
        reason="Reword demonstration",
        name="Demonstration sheet",
    )
    stale = submit(client, edit_page, "save", reason="Keep current scope")
    stale_form = stale.context["form"]
    assert "case_types" in stale_form.errors
    assert not stale_form.stale
    main = main_content(stale)
    assert "Newer version available" not in main
    assert "Use current revision" in main
    selected = stale_form.pickers[0].selected[0]
    assert surgical.name in selected.label and renamed.name in selected.current_label
    assert stale_form.state["case_types"][0]["revision"] == 1
    second = services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=renamed.revision,
        reason="Reword demonstration again",
        name="Demonstration paper",
    )
    first_review = submit(client, stale, selected.review_action)
    assert posted(first_review)["reason"] == "Keep current scope"
    assert "case_types" in first_review.context["form"].errors
    assert first_review.context["form"].state["case_types"][0]["revision"] == renamed.revision
    assert not submit(client, first_review, "preview").context["preview"]
    second_review = submit(
        client, first_review, first_review.context["form"].pickers[0].selected[0].review_action
    )
    assert_redraw(second_review)
    assert second_review.context["form"].state["case_types"][0]["revision"] == second.revision
    removed = submit(client, second_review, f"remove-case_types:{surgical.pk}")
    assert not removed.context["form"].state["case_types"]
    assert "case_types" in submit(client, removed, "save").context["form"].errors
    old_again = submit(client, removed, "add-case_types", case_types=old_case_type)
    assert "case_types" in old_again.context["form"].errors
    assert submit(client, second_review, "save").status_code == 302
    assert latest(starter).case_types[0].revision == second.revision
    assert remote(client, edit_page, "case_types").status_code == 403


def test_retire_keeps_stale_scope_but_restoring_requires_fresh_scope(
    signed_in, keeper, punch, starter
):
    client = signed_in
    old = latest(starter)
    services.update_procedure(
        actor=keeper,
        procedure_id=punch.pk,
        expected_revision=punch.revision,
        reason="Retire example",
        is_active=False,
    )
    retired = submit(client, client.get(url("retire", starter.pk)), reason="Retire example")
    assert retired.status_code == 302
    assert latest(starter) == replace(old, is_active=False)
    page = client.get(url("edit", starter.pk))
    assert b"Retired. Remove this entry" in page.content
    assert "procedures" in page.context["form"].errors
    failed = submit(client, page, "restore", reason="Review scope")
    assert posted(failed)["reason"] == "Review scope"
    assert not latest(starter).is_active
    reviewed = submit(client, failed, f"remove-procedures:{punch.pk}")
    assert_redraw(reviewed)
    assert b"Any procedure, including when none is recorded." in reviewed.content
    assert submit(client, reviewed, "restore").status_code == 302
    assert latest(starter) == replace(old, procedures=())


def test_maximum_editor_post_and_bounded_render(signed_in, keeper, surgical, settings):
    """Every order field, non-BMP text and the final open picker cross the actual request parser."""
    client = signed_in
    symbol = "🟦"
    procedures = Procedure.objects.bulk_create(
        [
            Procedure(code=f"DEMO-{n:03d}", name=f"{n:03d}" + symbol * 77)
            for n in range(templates.MAX_REFERENCES - 1)
        ]
    )
    count = templates.MAX_OPTIONS // templates.MAX_ITEMS
    questions = []
    for _ in range(templates.MAX_ITEMS):
        options = tuple(Option(str(i) + symbol * (templates.OPTION_MAX - 1)) for i in range(count))
        previous = questions[-1] if questions else None
        questions.append(
            Item(
                symbol * templates.QUESTION_MAX,
                Kind.MULTIPLE,
                True,
                options=options,
                condition=Condition(previous.key, previous.options[0].key) if previous else None,
            )
        )
    groups = [
        Section(symbol * templates.NAME_MAX, [question])
        for question in questions[: templates.MAX_SECTIONS - 1]
    ]
    groups.append(Section(symbol * templates.NAME_MAX, questions[templates.MAX_SECTIONS - 1 :]))
    saved = templates.create_template(
        actor=keeper,
        code="DEMO-LARGE",
        name=symbol * templates.NAME_MAX,
        protocol_name=symbol * templates.PROTOCOL_MAX,
        edition=symbol * templates.EDITION_MAX,
        sections=groups,
        case_types={surgical.pk: surgical.revision},
        procedures={row.pk: row.revision for row in procedures},
    )
    path = url("edit", saved.pk)
    with CaptureQueriesContext(connection) as queries:
        page = client.get(path)
    assert len(queries) <= 25
    form = page.context["form"]
    assert len(form.sections) == templates.MAX_SECTIONS
    assert sum(len(section.items) for section in form.sections) == templates.MAX_ITEMS
    assert (
        sum(len(row.options) for section in form.sections for row in section.items)
        == templates.MAX_OPTIONS
    )
    last = form.sections[-1].items[-1]
    page = submit(client, page, f"choose-condition:{last.key}")
    form = page.context["form"]
    assert len(form.fields["condition"].choices) == 1 + templates.MAX_OPTIONS - count
    data = {
        **posted(page),
        "command": "save",
        "reason": "Exercise all limits",
        "name": "A" + symbol * (templates.NAME_MAX - 1),
        "csrfmiddlewaretoken": "x" * 64,
    }
    body = urlencode(data)
    assert len(data) < settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    assert len(body) < settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    saved_page = client.post(path, body, content_type="application/x-www-form-urlencoded")
    assert saved_page.status_code == 302
    saved.refresh_from_db()
    assert saved.revision == 2
    reloaded = latest(saved)
    assert len(reloaded.procedures) == templates.MAX_REFERENCES - 1
    assert len(reloaded.sections[-1].items[-1].options) == count
    assert (
        reloaded.sections[-1].items[-1].condition.option_key
        == reloaded.sections[-1].items[-2].options[0].key
    )


def test_no_implicit_removal_of_sections_or_questions(signed_in, starter):
    client = signed_in
    page = client.get(url("edit", starter.pk))
    appearance, details = assert_redraw(page)
    colour, shapes = appearance.items
    removed = submit(client, page, f"remove-question:{shapes.key}", reason="Remove shapes")
    assert len(removed.context["form"].sections[0].items) == 1
    assert details.items[0].question.name in removed.context["form"].errors
    removed = submit(client, removed, f"remove-section:{details.key}")
    (remaining,) = assert_redraw(removed)
    assert remaining.key == appearance.key and remaining.items[0].key == colour.key
    assert (
        submit(client, removed, f"remove-section:{remaining.key}")
        .context["form"]
        .non_field_errors()
    )
    assert (
        submit(client, removed, f"remove-question:{colour.key}").context["form"].non_field_errors()
    )
    assert submit(client, removed, "save").status_code == 302
    (kept,) = latest(starter).sections
    assert kept.key == appearance.key and kept.items[0].key == colour.key


def test_scope_lookup_rejects_wrong_template_and_late_selection(
    signed_in, starter, keeper, surgical
):
    client = signed_in
    create = client.get(url("create"))
    edit_page = client.get(url("edit", starter.pk))
    issued = choice(create, "case_types", surgical)
    other_scope = submit(client, edit_page, "add-case_types", case_types=issued)
    assert "this form" in str(other_scope.context["form"].errors["case_types"])
    services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=1,
        reason="Rename paper",
        name="Paper renamed",
    )
    stale = submit(client, create, "add-case_types", case_types=issued)
    original = stale.context["form"].state["case_types"][0]
    assert original["name"] == surgical.name and original["revision"] == 1
    assert "case_types" in stale.context["form"].errors
    assert b"Paper renamed" in stale.content
    assert "case_types" in submit(client, stale, "preview").context["form"].errors


@pytest.mark.parametrize("action", ["edit", "restore", "retire"])
def test_late_conflict_since_view_reading_disables_resubmission(
    signed_in, starter, keeper, monkeypatch, action
):
    """A concurrent save can land between the form check and the service lock."""
    client = signed_in
    if action == "restore":
        starter = retire(keeper, starter)
    page = client.get(url("retire" if action == "retire" else "edit", starter.pk))
    service_name = "retire_template" if action == "retire" else "update_template"
    service = getattr(templates, service_name)
    update = templates.update_template

    def after_another_save(**kwargs):
        from .test_report_template_services import published_fields

        update(
            actor=keeper,
            template_id=starter.pk,
            expected_revision=starter.revision,
            reason="Another editor",
            **{**published_fields(latest(starter)), "name": "Other paper"},
        )
        return service(**kwargs)

    monkeypatch.setattr(templates, service_name, after_another_save)
    command = {"edit": "save", "restore": "restore", "retire": None}[action]
    proposal = {} if action == "retire" else {"edition": "B"}
    response = submit(client, page, command, reason="Pending correction", **proposal)
    assert response.status_code == 200
    assert response.context["form"].stale
    assert posted(response)["reason"] == "Pending correction"
    assert_stale_guidance(response)
    if action != "retire":
        assert posted(response)["edition"] == "B"
    assert starter.revisions.count() == (3 if action == "restore" else 2)
    assert latest(starter).name == "Other paper"


def test_transient_database_failure_keeps_reason_and_proposal(signed_in, starter, monkeypatch):
    from django.db import DatabaseError

    class Contention(Exception):
        sqlstate = "40001"

    def busy(**kwargs):
        raise DatabaseError from Contention

    client = signed_in
    page = client.get(url("edit", starter.pk))
    with monkeypatch.context() as patch:
        patch.setattr(templates, "update_template", busy)
        refused = submit(client, page, "save", reason="Adjust wording", name="Paper review")
    assert refused.context["form"].non_field_errors()
    assert posted(refused)["name"] == "Paper review"
    assert posted(refused)["reason"] == "Adjust wording"
    assert refused.context["form"].version == 1
    assert starter.revisions.count() == 1
    assert submit(client, refused, "save").status_code == 302
    assert starter.revisions.count() == 2


def test_multiline_labels_keep_the_reviewed_text_after_native_or_enhanced_redraw(
    signed_in, keeper, surgical
):
    client = signed_in
    template = templates.create_template(
        actor=keeper,
        name="Demonstration — Paper",
        code="LINES",
        protocol_name="Paper\r\nguide",
        edition="Volume\n2",
        case_types={surgical.pk: surgical.revision},
        sections=[
            Section(
                "Fold\rpattern",
                [Item("Which\ncolour?", Kind.SINGLE, False, options=(Option("Sky\r\nblue"),))],
            )
        ],
    )
    original = latest(template)
    page = client.get(url("edit", template.pk))
    for ending in ("\n", "\r\n"):
        form = page.context["form"]
        fields = [form["protocol_name"], form["edition"], form.sections[0].name]
        question = form.sections[0].items[0]
        fields.extend([question.question, question.options[0].label])
        assert all(field.widget_type == "textarea" for field in fields)
        browser_values = {field.name: ending.join(field.value().splitlines()) for field in fields}
        page = submit(client, page, "refresh", **browser_values)
        assert_redraw(page)
    assert (
        submit(client, page, "save", name="Demonstration — Sheet", reason="Rename").status_code
        == 302
    )
    assert latest(template) == replace(original, name="Demonstration — Sheet")
