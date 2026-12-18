"""The staff routes show the saved scope and definition with bounded list reads."""

from dataclasses import replace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.db import connection
from django.test.html import Element, parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog import report_templates as templates
from catalog import services
from catalog.models import ReportTemplate
from catalog.report_templates import Condition, Item, Kind, Option, Section
from core.templatetags.navigation import ROUTE_ITEMS

from .conftest import KEEPERS, READ_ONLY
from .test_report_template_editor import choice, submit
from .test_report_template_services import edit, fields, retire

pytestmark = pytest.mark.django_db


def url(route, *args, **query):
    return reverse(f"catalog:report-template-{route}", args=args, query=query)


def elements(node):
    for child in node.children:
        if isinstance(child, Element) and child.name != "template":
            yield child
            yield from elements(child)


def main(response):
    return next(
        node for node in elements(parse_html(response.content.decode())) if node.name == "main"
    )


def assert_no_write_controls(content, paper):
    detail = url("detail", paper.pk)
    write_paths = {f"{url('list')}new/", f"{detail}edit/", f"{detail}retire/"}
    for node in elements(content):
        attrs = dict(node.attributes)
        for attr in ("href", "action", "formaction"):
            assert urlsplit(attrs.get(attr, "")).path not in write_paths
        if node.name in {"a", "button"}:
            assert "Edit" not in node.children
            for action in ("New", "Edit", "Retire", "Restore"):
                assert f"{action} report template" not in str(node)


def link_in(content, label):
    return next(
        dict(node.attributes)["href"]
        for node in elements(content)
        if node.name == "a" and label in node.children
    )


def fact_in(content, label):
    nodes = iter(elements(content))
    assert any(node.name == "dt" and node.children == [label] for node in nodes)
    value = next(nodes)
    assert value.name == "dd"
    return value


def assert_case_type_review_control(response, *, stale):
    content = main(response)
    assert ("Use current revision" in content) == stale
    controls = [
        dict(node.attributes)
        for node in elements(content)
        if node.name == "button" and "Use current revision" in node.children
    ]
    if stale:
        (control,) = controls
        assert control["name"] == "command"
        assert control["value"].startswith("review-case_types:")
    else:
        assert controls == []


def assert_action_navigation(response, title, list_url, cancel_url):
    assert response.status_code == 200
    assert response.context["page_title"] == title
    assert response.context["list_url"] == list_url
    document = parse_html(response.content.decode())
    sidebar = next(
        node for node in elements(document) if dict(node.attributes).get("id") == "vr-nav"
    )
    (current,) = [
        link for link in elements(sidebar) if dict(link.attributes).get("aria-current") == "page"
    ]
    assert "Reference data" in current
    breadcrumb = next(
        node
        for node in elements(document)
        if node.name == "nav" and dict(node.attributes).get("aria-label") == "Breadcrumb"
    )
    assert link_in(breadcrumb, "Report templates") == list_url
    assert title in breadcrumb
    assert link_in(main(response), "Cancel") == cancel_url


@pytest.fixture
def paper(keeper, surgical):
    return templates.create_template(
        actor=keeper,
        **fields(surgical, name="Demonstration — Paper fold diagram", protocol_name="Paper design"),
        reason="Add example",
    )


def read_routes(paper):
    return {"list": (), "detail": (paper.pk,), "history": (paper.pk,), "version": (paper.pk, 1)}


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_staff_reads_and_reference_data_navigation(client, make_user, paper, role):
    client.force_login(make_user(f"demo-{role}", role))
    for page, args in read_routes(paper).items():
        response = client.get(url(page, *args))
        assert response.status_code == 200
        assert paper.name.encode() in response.content
        assert "no-store" in response.headers["Cache-Control"]
        assert ROUTE_ITEMS[f"catalog:report-template-{page}"] == "reference-data"
        if role in READ_ONLY or page in {"history", "version"}:
            assert_no_write_controls(main(response), paper)


def test_portal_roleless_and_anonymous_access_and_unsupported_methods(
    client, make_user, reader, portal_user, paper
):
    routes = [url(page, *args) for page, args in read_routes(paper).items()]
    for path in routes:
        assert client.get(path).status_code == 302
    for account in (portal_user, make_user("roleless", is_staff=True, is_superuser=True)):
        client.force_login(account)
        for path in routes:
            assert client.get(path).status_code == 403
    client.force_login(reader)
    for path in routes:
        assert client.head(path).status_code == 200
        assert client.post(path).status_code == 405
    assert client.get(url("version", paper.pk, 2)).status_code == 404
    assert client.get(url("detail", paper.pk + 1)).status_code == 404


def test_list_filters_sort_and_return_url(client, reader, keeper, paper, surgical):
    other = templates.create_template(
        actor=keeper, **fields(surgical, code="FOLD", name="Paper folds")
    )
    retire(keeper, other)
    client.force_login(reader)
    response = client.get(url("list", q="paper", sort="-name"))
    assert list(response.context["page_obj"]) == [other, paper]
    assert list(response.context["filter_form"].fields) == ["q", "active"]
    assert b'data-vr-grid="catalog.report_templates"' in response.content
    assert b'data-vr-grid-version="1"' in response.content
    assert b'aria-current="page">Report templates</a>' in response.content
    assert list(client.get(url("list", q="DEMO-a", active="yes")).context["page_obj"]) == [paper]
    assert list(client.get(url("list", active="no")).context["page_obj"]) == [other]
    invalid = client.get(url("list", active="unknown"))
    assert not invalid.context["page_obj"]
    assert "active" in invalid.context["filter_form"].errors
    assert b"No report templates match these filters" in client.get(url("list", q="Zebra")).content

    list_state = "q=paper&active=yes&sort=-name&per_page=50&page=2&extra=ignored"
    detail = client.get(url("detail", paper.pk, list=list_state))
    history = client.get(detail.context["history_url"])
    for response in (detail, history):
        assert parse_qs(urlsplit(response.context["list_url"]).query) == {
            "q": ["paper"],
            "active": ["yes"],
            "sort": ["-name"],
            "per_page": ["50"],
            "page": ["2"],
        }
        assert "ignored" not in response.context["detail_url"]


def test_empty_list(client, reader):
    client.force_login(reader)
    assert b"No report templates yet" in client.get(url("list")).content


@pytest.mark.parametrize("stale", [False, True], ids=["current-scope", "stale-scope"])
def test_keeper_action_links_match_state_and_carry_filtered_list_context(
    client, keeper, surgical, paper, stale
):
    client.force_login(keeper)
    if stale:
        services.update_case_type(
            actor=keeper,
            case_type_id=surgical.pk,
            expected_revision=surgical.revision,
            reason="Rename this reference",
            name="Revised reference",
        )
    filters = {"q": "paper", "active": "all", "sort": "-name", "per_page": 50, "page": 1}
    list_url = url("list", **filters)
    list_state = urlencode(filters)
    detail_url = url("detail", paper.pk, list=list_state)
    listing = main(client.get(list_url))
    assert link_in(listing, paper.name) == detail_url
    create_url = link_in(listing, "New report template")
    assert create_url == url("create", list=list_state)
    assert_action_navigation(client.get(create_url), "New report template", list_url, list_url)
    for action in ("create", "edit", "retire"):
        assert ROUTE_ITEMS[f"catalog:report-template-{action}"] == "reference-data"

    active = main(client.get(detail_url))
    assert ("Scope needs review" in active) == stale
    assert "Restore report template" not in active
    edit_url = link_in(active, "Edit")
    retire_url = link_in(active, "Retire report template")
    assert edit_url == url("edit", paper.pk, list=list_state)
    assert retire_url == url("retire", paper.pk, list=list_state)
    editor = client.get(edit_url)
    assert_action_navigation(editor, "Edit report template", list_url, detail_url)
    assert_case_type_review_control(editor, stale=stale)
    retirement = client.get(retire_url)
    assert_action_navigation(retirement, "Retire report template", list_url, detail_url)

    retired = retire(keeper, paper)
    inactive = main(client.get(detail_url))
    assert ("Scope needs review" in inactive) == stale
    assert link_in(inactive, "Restore report template") == edit_url
    assert not any(
        node.name == "a" and urlsplit(dict(node.attributes)["href"]).path == url("retire", paper.pk)
        for node in elements(inactive)
    )
    restoration = client.get(edit_url)
    assert_action_navigation(restoration, "Restore report template", list_url, detail_url)
    assert_case_type_review_control(restoration, stale=stale)
    assert retired.revisions.count() == 2
    assert_no_write_controls(main(client.get(url("version", paper.pk, 2))), paper)


def test_saved_keeper_actions_return_to_the_record_with_list_context(client, keeper, surgical):
    client.force_login(keeper)
    filters = {"q": "FOLD", "active": "all", "sort": "-name", "per_page": 50, "page": 1}
    list_url = url("list", **filters)
    create = client.get(link_in(main(client.get(list_url)), "New report template"))
    (section,) = create.context["form"].sections
    (question,) = section.items
    saved = submit(
        client,
        create,
        "save",
        name="Paper folds",
        code="FOLD",
        case_types=choice(create, "case_types", surgical),
        **{
            section.name.name: "Shapes",
            question.question.name: "Shape name",
            question.kind.name: Kind.TEXT.value,
        },
    )
    assert saved.status_code == 302
    paper = ReportTemplate.objects.get(code="FOLD")
    detail_url = url("detail", paper.pk, list=urlencode(filters))
    assert saved.url == detail_url
    for label, command, changes in (
        ("Edit", "save", {"name": "Revised paper folds", "reason": "Rename example"}),
        ("Retire report template", None, {"reason": "Archive example"}),
        ("Restore report template", "restore", {"reason": "Reuse example"}),
    ):
        detail = client.get(detail_url)
        assert detail.context["list_url"] == list_url
        action = client.get(link_in(main(detail), label))
        saved = submit(client, action, command, **changes)
        assert saved.status_code == 302
        assert saved.url == detail_url
    assert client.get(detail_url).context["list_url"] == list_url
    assert paper.revisions.count() == 4


def test_history_and_preview_keep_frozen_labels_when_scope_and_template_change(
    client, keeper, make_user, reader, surgical, punch
):
    template = templates.create_template(
        actor=keeper,
        **fields(
            surgical,
            name="Original paper pattern",
            protocol_name="Original guide",
            procedures={punch.pk: punch.revision},
        ),
        reason="Initial wording",
    )
    author = make_user("second-keeper", "supervisor", first_name="Ada", last_name="Example")
    appearance, details = templates.frozen_template(templates.current_template(template)).sections
    colour, shapes = appearance.items
    blue, amber = colour.options
    changed_colour = replace(
        colour, question="Paper colour", options=(blue, replace(amber, label="Gold"))
    )
    later = edit(
        author,
        template,
        name="Paper pattern revised",
        reason="Rename example",
        sections=(replace(appearance, items=(changed_colour, shapes)), details),
    )
    services.update_procedure(
        actor=keeper,
        procedure_id=punch.pk,
        expected_revision=punch.revision,
        reason="Update the label",
        name="Later wording for procedure",
    )
    retired = retire(author, later, reason="Example retired")
    client.force_login(reader)

    latest = client.get(url("detail", retired.pk))
    assert latest.context["is_current"] and latest.context["revision"].sequence == 3
    detail_body = str(main(latest))
    stale_notice = next(
        node
        for node in elements(main(latest))
        if node.name == "div" and "alert-warning" in dict(node.attributes).get("class", "").split()
    )
    assert dict(stale_notice.attributes)["role"] == "status"
    assert 'data-tone="warning"' in str(stale_notice) and "Scope needs review" in stale_notice
    assert detail_body.index("Scope needs review") < detail_body.index(
        'id="template-details-heading"'
    )
    listed = next(
        node
        for node in elements(main(client.get(url("list"))))
        if node.name == "tr" and "Paper pattern revised" in node
    )
    assert "Scope needs review" in listed
    assert b"Later wording for procedure" not in latest.content
    assert not latest.context["definition"].is_active
    assert "“Paper colour” (section 1, question 1) is “Gold”.".encode() in latest.content

    history = client.get(url("history", retired.pk))
    assert [row.sequence for row in history.context["versions"]] == [3, 2, 1]
    for wording in (
        "Original paper pattern",
        "Paper pattern revised",
        "Initial wording",
        "Rename example",
        "Example retired",
        "Ada Example",
    ):
        assert wording.encode() in history.content
    for sequence in (1, 2, 3):
        assert url("version", retired.pk, sequence).encode() in history.content

    previous = client.get(url("version", retired.pk, 1))
    assert previous.context["page_title"] == "Original paper pattern, version 1"
    assert previous.context["definition"].is_active
    assert b"Earlier version" in previous.content
    assert "Scope needs review" not in main(previous)
    assert b"Original guide" in previous.content
    assert "“Colour” (section 1, question 1) is “Amber”.".encode() in previous.content
    procedures = fact_in(main(previous), "Procedures")
    assert [node.children for node in elements(procedures) if node.name == "li"] == [
        [f"{punch.name} ({punch.code}, revision 1)"]
    ]
    assert b"Later wording for procedure" not in previous.content
    assert b"Any procedure, including when none is recorded" not in previous.content


def test_preview_identifies_duplicate_labels_by_position_and_shows_all_answer_types(
    client, reader, keeper, surgical
):
    single = Item("Which colour?", Kind.SINGLE, True, options=(Option("Blue"),))
    multiple = Item("Which colour?", Kind.MULTIPLE, False, options=(Option("Blue"),))
    measure = Item(
        "Width",
        Kind.NUMBER,
        True,
        unit="cm",
        condition=Condition(multiple.key, multiple.options[0].key),
    )
    note = Item(
        "<Paper note>",
        Kind.TEXT,
        False,
        condition=Condition(single.key, single.options[0].key),
    )
    sections = [
        Section("Colours", [single, multiple]),
        Section("Size", [measure]),
        Section("Note", [note]),
        Section("Date folded", [Item("When?", Kind.DATE, False)]),
    ]
    template = templates.create_template(actor=keeper, **fields(surgical, sections=sections))
    client.force_login(reader)
    response = client.get(url("detail", template.pk))
    procedures = fact_in(main(response), "Procedures")
    assert procedures.children == ["Any procedure, including when none is recorded"]
    assert b"<Paper note>" not in response.content
    for wording in (
        "Definition preview",
        "Any procedure, including when none is recorded",
        "On this page",
        "Single choice · Required",
        "Multiple choices · Optional",
        "Number with unit · Required",
        "Unit <strong>cm</strong>",
        "Text · Optional",
        "Date · Optional",
        "Shown only if the answer to “Which colour?” (section 1, question 1) is “Blue”.",
        "Shown only if the answer to “Which colour?” (section 1, question 2) includes “Blue”.",
        "&lt;Paper note&gt;",
    ):
        assert wording.encode() in response.content
    assert (
        b"<input"
        not in response.content.split(b'id="definition-preview-heading"', 1)[1].split(
            b"</section>", 1
        )[0]
    )


def test_report_template_list_queries_do_not_grow_with_page_size(client, keeper, reader, surgical):
    for i in range(105):
        templates.create_template(
            actor=keeper,
            **fields(
                surgical,
                code=f"PAPER{i}",
                name=f"Paper {i:03d}",
                sections=[Section("Paper", [Item("Size", Kind.TEXT, False)])],
            ),
        )
    client.force_login(reader)
    with CaptureQueriesContext(connection) as few:
        small = client.get(url("list", per_page=25))
    with CaptureQueriesContext(connection) as many:
        large = client.get(url("list", per_page=100))
    assert small.status_code == large.status_code == 200
    assert len(small.context["page_obj"]) == 25
    assert len(large.context["page_obj"]) == 100
    assert large.context["page_obj"].paginator.count == 105
    assert len(many) <= min(25, len(few) + 1)


def test_history_loads_only_one_page_with_its_authors_and_no_definitions(
    client, reader, keeper, paper
):
    for number in range(2, 31):
        paper = edit(keeper, paper, name=f"Paper {number}", reason=f"Rename to Paper {number}")
    client.force_login(reader)
    with CaptureQueriesContext(connection) as cold_queries:
        cold = client.get(url("history", paper.pk))
    with CaptureQueriesContext(connection) as first_queries:
        first = client.get(url("history", paper.pk))
    with CaptureQueriesContext(connection) as last_queries:
        last = client.get(url("history", paper.pk, page=2))
    assert cold.status_code == first.status_code == last.status_code == 200
    assert len(first.context["versions"]) == 25
    assert len(last.context["versions"]) == 5
    assert last.context["versions"][-1].sequence == 1
    assert all("data" in row.get_deferred_fields() for row in first.context["versions"])
    assert b'aria-label="Next page"' in first.content
    assert b'aria-label="Previous page"' in last.content
    assert len(first_queries) == len(last_queries)
    for queries in (cold_queries, first_queries, last_queries):
        assert len(queries) <= 25
        version_reads = [
            query["sql"]
            for query in queries
            if 'FROM "catalog_reporttemplaterevision"' in query["sql"]
        ]
        assert len(version_reads) == 2
        assert 'JOIN "accounts_user"' in version_reads[1]
        assert '"catalog_reporttemplaterevision"."data"' not in version_reads[1]
