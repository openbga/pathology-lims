"""The keeper, reviewed version, reason and attributable change commit together."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from catalog import report_templates as templates
from catalog import services
from catalog.models import ReportTemplate, ReportTemplateRevision
from catalog.report_templates import Condition, Item, Kind, Option, Section
from core.audit import snapshot
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

TRICKY = 'Paper ", : " \\ tab\tline\r\n漢字 e\u0301 \x1f \u2028 \U0001f4cb end'


def fields(case_type, **changes):
    colours = (Option("Blue"), Option("Amber"))
    shade = Item("Colour", Kind.SINGLE, True, options=colours)
    shapes = Item(
        "Shapes",
        Kind.MULTIPLE,
        False,
        options=(Option("Star"), Option("Circle")),
        condition=Condition(shade.key, colours[1].key),
    )
    size = Item(
        "Width",
        "number",
        True,
        unit="cm",
        condition=Condition(shapes.key, shapes.options[0].key),
    )
    return {
        "code": " demo-a ",
        "name": " Demo paper ",
        "protocol_name": TRICKY,
        "edition": " 2 ",
        "case_types": {case_type.pk: case_type.revision},
        "procedures": {},
        "sections": [
            Section("Appearance", [shade, shapes]),
            Section("Details", [size, Item(TRICKY, "text", False), Item("Made", "date", False)]),
        ],
        **changes,
    }


def published_fields(definition):
    return {
        "code": definition.code,
        "name": definition.name,
        "protocol_name": definition.protocol_name,
        "edition": definition.edition,
        "case_types": {row.id: row.revision for row in definition.case_types},
        "procedures": {row.id: row.revision for row in definition.procedures},
        "sections": definition.sections,
    }


def latest(template):
    return templates.frozen_template(templates.current_template(template))


def edit(actor, template, reason="Change wording", **changes):
    return templates.update_template(
        actor=actor,
        template_id=template.pk,
        expected_revision=template.revision,
        reason=reason,
        **{**published_fields(latest(template)), **changes},
    )


def retire(actor, template, reason="Retire example"):
    return templates.retire_template(
        actor=actor, template_id=template.pk, expected_revision=template.revision, reason=reason
    )


@pytest.fixture
def template(keeper, surgical):
    return templates.create_template(actor=keeper, **fields(surgical), reason="  Add example  ")


def test_preview_does_not_publish_and_real_changes_have_exact_history(
    keeper, make_user, surgical, django_assert_num_queries
):
    proposed = fields(surgical)
    preview = templates.preview_template(actor=keeper, **proposed)
    assert preview.code == "DEMO-A" and preview.name == "Demo paper"
    assert not ReportTemplate.objects.exists()
    assert not AuditEvent.objects.filter(object_type="catalog.reporttemplate").exists()
    template = templates.create_template(actor=keeper, **proposed, reason="  Create  ")
    first = templates.current_template(template)
    original = templates.frozen_template(first)
    assert original.edition == "2" and original.protocol_name == TRICKY
    assert original.sections[1].items[1].question == TRICKY
    assert original.case_types == (
        templates.Reference(surgical.pk, surgical.revision, surgical.code, surgical.name),
    )
    assert original.procedures == ()
    assert first.data["format"] == "pl.report-template/1"
    assert first.data["template_id"] == template.pk
    admin = make_user("other", "admin")
    renamed = edit(admin, template, name="Renamed")
    changed = edit(admin, renamed, edition="3", reason="Revise edition")
    retired = retire(keeper, changed)
    restored = edit(keeper, retired, reason="Restore example")
    versions = list(templates.template_history(restored.pk))
    assert [row.sequence for row in versions] == [5, 4, 3, 2, 1]
    assert [row.is_active for row in versions] == [True, False, True, True, True]
    with django_assert_num_queries(0):
        assert [row.created_by for row in reversed(versions)] == [
            keeper,
            admin,
            admin,
            keeper,
            keeper,
        ]
        assert all("data" in row.get_deferred_fields() for row in versions)
    previous = {}
    for row in reversed(versions):
        event = row.audit_event
        encoded = json.dumps(row.data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        assert hashlib.sha256(encoded.encode()).hexdigest() == row.data_sha256
        assert event.before == previous
        assert event.after == {
            "id": template.pk,
            "code": template.code,
            "name": row.name,
            "is_active": row.is_active,
            "revision": row.sequence,
            "data_sha256": row.data_sha256,
        }
        assert event.object_id == str(template.pk)
        assert event.object_type == "catalog.reporttemplate"
        assert event.action == (
            "reporttemplate.created" if row.sequence == 1 else "reporttemplate.updated"
        )
        assert event.actor == row.created_by and row.created_at == event.occurred_at
        assert event.reason == row.reason
        previous = event.after
    assert [row.reason for row in reversed(versions)] == [
        "Create",
        "Change wording",
        "Revise edition",
        "Retire example",
        "Restore example",
    ]
    assert previous == {**snapshot(restored), "data_sha256": versions[0].data_sha256}
    assert templates.frozen_template(versions[-1]) == original
    assert latest(template).sections == original.sections
    assert versions[0].data_sha256 == versions[2].data_sha256 != versions[1].data_sha256


def test_stale_edits_reasons_permanent_code_and_active_names(keeper, template, surgical):
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        edit(keeper, template, name=f" {template.name} ")
    with pytest.raises(ValidationError, match=services.CODE_FIXED):
        edit(keeper, template, code="OTHER")
    for reason in (" ", None, 1, "\x00", "\ud800"):
        with pytest.raises(ValidationError):
            edit(keeper, template, name="Changed", reason=reason)
        with pytest.raises(ValidationError):
            retire(keeper, template, reason=reason)
    with pytest.raises(ValidationError, match="already has this name"):
        templates.create_template(
            actor=keeper, **fields(surgical, code="OTHER", name=template.name.upper())
        )
    retired = retire(keeper, template)
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        retire(keeper, retired)
    with pytest.raises(ValidationError, match="already uses this code"):
        templates.create_template(actor=keeper, **fields(surgical))
    templates.create_template(actor=keeper, **fields(surgical, code="OTHER"))
    with pytest.raises(ValidationError, match="already has this name"):
        edit(keeper, retired)
    for operation in (edit, retire):
        with pytest.raises(ValidationError) as error:
            operation(keeper, template)
        assert error.value.code == "changed"
    with pytest.raises(ValidationError, match="changed"):
        templates.preview_template(
            actor=keeper, template_id=template.pk, expected_revision=1, **fields(surgical)
        )
    assert template.revisions.count() == 2


def test_only_current_keepers_preview_publish_edit_or_retire(
    keeper, reader, portal_user, make_user, template, surgical
):
    lost = make_user("lost", "supervisor")
    lost.groups.clear()
    disabled = make_user("former", "supervisor")
    type(disabled).objects.filter(pk=disabled.pk).update(is_active=False)
    for actor in (reader, portal_user, make_user("unassigned"), lost, disabled):
        with pytest.raises(PermissionDenied):
            templates.create_template(actor=actor, **fields(surgical))
        with pytest.raises(PermissionDenied):
            templates.preview_template(actor=actor, **fields(surgical))
        with pytest.raises(PermissionDenied):
            edit(actor, template, name="Changed")
        with pytest.raises(PermissionDenied):
            retire(actor, template)
    assert template.revisions.count() == 1


@pytest.mark.parametrize("failure", ["audit", "revision"])
def test_failure_rolls_back_parent_revision_and_event(
    failure, keeper, template, surgical, monkeypatch
):
    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic failure")

    if failure == "audit":
        monkeypatch.setattr(templates, "record_event", fail)
    else:
        monkeypatch.setattr(ReportTemplateRevision.objects, "create", fail)
    with pytest.raises(RuntimeError, match="Synthetic failure"):
        templates.create_template(actor=keeper, **fields(surgical, code="OTHER", name="Second"))
    with pytest.raises(RuntimeError, match="Synthetic failure"):
        edit(keeper, template, name="Change")
    with pytest.raises(RuntimeError, match="Synthetic failure"):
        retire(keeper, template)
    assert ReportTemplate.objects.get().revision == 1
    assert ReportTemplateRevision.objects.count() == 1
    assert AuditEvent.objects.filter(object_type="catalog.reporttemplate").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("retirement", [True, False])
def test_competing_saves_publish_exactly_one_change(retirement, keeper, template, make_user):
    other = make_user("second", "supervisor")
    start = Barrier(2)
    original = published_fields(latest(template))

    def save(actor, name):
        try:
            start.wait(timeout=20)
            if name is None:
                return retire(actor, template)
            return templates.update_template(
                actor=actor,
                template_id=template.pk,
                expected_revision=1,
                reason="Change name",
                **{**original, "name": name},
            )
        except ValidationError as error:
            assert error.code == "changed"
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(save, keeper, "First edit")
        b = pool.submit(save, other, None if retirement else "Second edit")
        results = [a.result(timeout=30), b.result(timeout=30)]
    assert results.count(None) == 1
    template.refresh_from_db()
    assert template.revision == template.revisions.count() == 2
    current = templates.current_template(template)
    assert current.created_by == (keeper if results[0] else other)
    assert current.is_active == template.is_active and current.name == template.name
    assert AuditEvent.objects.filter(object_type="catalog.reporttemplate").count() == 2


@pytest.mark.django_db(transaction=True)
def test_writers_and_selection_refuse_a_stale_snapshot(keeper, template):
    revision = templates.current_template(template)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            retire(keeper, template)
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            templates.hold_template_revision(revision.pk, case_type_id=1)
