"""PostgreSQL guards around laboratory-authored report template versions."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from catalog import report_templates as templates
from catalog.models import Procedure, ReportTemplate, ReportTemplateRevision
from catalog.revisions import checksum
from core.audit import record_event, snapshot

from .test_report_template_services import fields
from .test_report_template_services import template as template

pytestmark = pytest.mark.django_db
MIGRATION = "0010_report_templates"
PREVIOUS = ("catalog", "0009_gynecology_unsatisfactory")


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_database_requires_an_active_first_version_and_complete_history():
    for values in ({"revision": 2}, {"is_active": False}, {"name": "\u00a0"}, {"code": "bad"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            ReportTemplate.objects.create(**{"code": "DEMO", "name": "Paper", **values})
    with pytest.raises(IntegrityError, match="attributed report template"), transaction.atomic():
        ReportTemplate.objects.create(code="DEMO", name="Paper")
        immediate()
    assert not ReportTemplate.objects.exists()


def test_even_a_detached_template_audit_blocks_reversal(keeper):
    guard = import_module(f"catalog.migrations.{MIGRATION}").REVERSE_GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
    record_event(actor=keeper, obj=ReportTemplate(pk=101), action="reporttemplate.updated")
    with (
        pytest.raises(DatabaseError, match="while report template history exists"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_legacy_rows_reverses_empty_and_keeps_real_history(keeper, surgical):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    target = ("catalog", MIGRATION)
    assert target in executor.loader.applied_migrations

    def apply_templates():
        upgrade = MigrationExecutor(connection)
        assert PREVIOUS in upgrade.loader.applied_migrations
        assert target not in upgrade.loader.applied_migrations
        plan = upgrade.migration_plan([target])
        assert [(step.app_label, step.name, undo) for step, undo in plan] == [
            ("catalog", MIGRATION, False)
        ]
        state = upgrade.migrate([target], plan=plan)
        assert target in MigrationExecutor(connection).loader.applied_migrations
        parent = state.apps.get_model("catalog", "ReportTemplate")
        history = state.apps.get_model("catalog", "ReportTemplateRevision")
        assert {field.name for field in parent._meta.local_fields} == {
            "id",
            "code",
            "name",
            "is_active",
            "revision",
        }
        assert {field.name for field in history._meta.local_fields} == {
            "id",
            "template",
            "sequence",
            "code",
            "name",
            "is_active",
            "created_at",
            "created_by",
            "reason",
            "audit_event",
            "data",
            "data_sha256",
        }
        assert history._meta.get_field("template").related_model is parent
        assert history._meta.get_field("audit_event").one_to_one

    try:
        legacy = executor.migrate([PREVIOUS]).apps
        OldProcedure = legacy.get_model("catalog", "Procedure")
        original = OldProcedure.objects.create(code="EARLY", name="Before")
        before = OldProcedure.objects.values().get(pk=original.pk)
        apply_templates()
        assert not ReportTemplate.objects.exists()
        assert Procedure.objects.values().get(pk=original.pk) == before
        overlap = OldProcedure.objects.create(code="LATER", name="During")
        MigrationExecutor(connection).migrate([PREVIOUS])
        assert OldProcedure.objects.get(pk=overlap.pk).name == "During"
        apply_templates()
        template = templates.create_template(
            actor=keeper, **fields(surgical, procedures={original.pk: original.revision})
        )
        revision = templates.current_template(template)
        with pytest.raises(DatabaseError, match="while report template history exists"):
            MigrationExecutor(connection).migrate([PREVIOUS])
        assert ("catalog", MIGRATION) in MigrationExecutor(connection).loader.applied_migrations
        assert templates.current_template(template).data_sha256 == revision.data_sha256
        assert Procedure.objects.values().get(pk=original.pk) == before
    finally:
        MigrationExecutor(connection).migrate(heads)


def test_fixed_parent_and_immutable_history_even_for_raw_sql(template):
    records = ReportTemplate.objects.filter(pk=template.pk)
    for change in (
        {"id": template.pk + 1, "revision": 2},
        {"code": "OTHER", "revision": 2},
        {"name": "Change"},
        {"name": "Skipped", "revision": 3},
        {"revision": 2, "name": "\u00a0"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            records.update(**change)
    with pytest.raises(IntegrityError, match="attributed report template"), transaction.atomic():
        records.update(name="Missing version", revision=2)
        immediate()
    for values in (
        {"code": template.code, "name": "Other"},
        {"code": "OTHER", "name": template.name.upper()},
    ):
        with pytest.raises(IntegrityError, match="duplicate key"), transaction.atomic():
            ReportTemplate.objects.create(**values)
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        template.revisions.update(data={})
    for table, message in (
        ("catalog_reporttemplate", "never deleted"),
        ("catalog_reporttemplaterevision", "Historical records"),
    ):
        with (
            pytest.raises(DatabaseError, match=message),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {table}")
    assert records.get().revision == 1 and template.revisions.count() == 1


def raw_revision(template, actor, body, *, change=None, wrong_actor=None):
    """Send matching version and audit data directly, except for an intentional mismatch."""
    previous = template.revisions.get()
    parent = ReportTemplate.objects.get(pk=template.pk)
    parent.revision = 2
    parent.is_active = change != "retired_with_edit"
    parent.save()
    if not parent.is_active:
        body["is_active"] = False
    digest = "0" * 64 if change == "checksum" else checksum(body)
    reason = " " if change == "blank" else "Edit"
    after = {**snapshot(parent), "data_sha256": digest}
    if change == "decimal":
        after["revision"] = 2.0
    if change == "after":
        after.pop("data_sha256")
    event = record_event(
        actor=actor,
        action="reporttemplate.created" if change == "action" else "reporttemplate.updated",
        obj=parent,
        before={} if change == "before" else previous.audit_event.after,
        after=after,
        reason=reason,
    )
    ReportTemplateRevision.objects.create(
        template=parent,
        sequence=2,
        code=parent.code,
        name=parent.name,
        is_active=parent.is_active,
        data=body,
        data_sha256=digest,
        created_by=wrong_actor or actor,
        created_at=event.occurred_at + timedelta(seconds=int(change == "time")),
        audit_event=event,
        reason="Different" if change == "reason" else reason,
    )
    immediate()


def test_a_revision_requires_the_keeper_and_matching_audit_and_digest(keeper, reader, template):
    for change in (
        "keeper",
        "actor",
        "time",
        "decimal",
        "before",
        "after",
        "action",
        "reason",
        "blank",
        "no_change",
        "retired_with_edit",
        "checksum",
    ):
        body = template.revisions.get().data
        if change != "no_change":
            body["edition"] = "New edition"
        expected = "checksum" if change == "checksum" else "attributed history"
        with pytest.raises(IntegrityError, match=expected), transaction.atomic():
            raw_revision(
                template,
                reader if change == "keeper" else keeper,
                body,
                change=change,
                wrong_actor=reader if change == "actor" else None,
            )
    assert template.revisions.count() == 1


def test_database_rejects_invalid_frozen_structure_scope_and_conditions(keeper, template):
    source = template.revisions.get().data
    first = source["sections"][0]["items"][0]
    second = source["sections"][0]["items"][1]
    for path, value in (
        (("format",), "other"),
        (("template_id",), float(template.pk)),
        (("name",), "Wrong"),
        (("protocol_name",), 7),
        (("edition",), "a" * 81),
        (("extra",), "Other"),
        (("case_types",), []),
        (("case_types",), source["case_types"] * 2),
        (("case_types", 0, "id"), 1.5),
        (("case_types", 0, "revision"), 2),
        (("case_types", 0, "code"), "OTHER"),
        (("procedures",), [{"id": 123}]),
        (("sections",), None),
        (("sections",), []),
        (("sections", 0, "items"), []),
        (("sections", 0, "name"), ""),
        (("sections", 0, "key"), first["key"]),
        (("sections", 0, "items", 0, "question"), " "),
        (("sections", 0, "items", 0, "kind"), "formula"),
        (("sections", 0, "items", 0, "unit"), "cm"),
        (("sections", 0, "items", 0, "required"), "true"),
        (("sections", 0, "items", 0, "options"), []),
        (("sections", 0, "items", 0, "options", 0, "label"), "AMBER"),
        (("sections", 0, "items", 0, "options", 0, "extra"), True),
        (("sections", 0, "items", 0, "key"), "not-a-key"),
        (("sections", 0, "items", 0, "condition"), second["condition"]),
        (("sections", 0, "items", 1, "condition", "option_key"), second["options"][0]["key"]),
        (("sections", 1, "items", 0, "unit"), "\n"),
        (("sections", 1, "items", 0, "unit"), "a\nb"),
        (("sections", 1, "items", 2, "options"), first["options"]),
    ):
        body = template.revisions.get().data
        body["edition"] = "New edition"
        target = body
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
        with (
            pytest.raises(IntegrityError, match="definition|current, active"),
            transaction.atomic(),
        ):
            raw_revision(template, keeper, body)
    assert template.revisions.count() == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Café", "Cafe\u0301"),
        ("Cafe\u0301", "Café"),
        ("Sky blue", "Sky  blue"),
        ("Sky \t\n\r\fblue", "SKY BLUE"),
        ("\tSky blue\n", "Sky blue"),
    ],
)
def test_database_rejects_equivalent_option_labels(keeper, template, first, second):
    body = template.revisions.get().data
    options = body["sections"][0]["items"][0]["options"]
    options[0]["label"], options[1]["label"] = first, second
    with pytest.raises(IntegrityError, match="complete, ordered report template definition"):
        with transaction.atomic():
            raw_revision(template, keeper, body)
    template.refresh_from_db()
    assert template.revision == template.revisions.get().sequence == 1
