"""The paper shapes definition belongs only to a fresh sealed demonstration."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from catalog import report_templates as templates
from catalog import seed
from catalog.models import CaseType, Procedure, ReportTemplate, ReportTemplateRevision
from core import demo, seeding
from core.management.commands import seed_demo
from core.models import AuditEvent, Lab

from .conftest import PASSWORD
from .test_report_template_services import edit, retire

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def catalog_demo(settings, monkeypatch):
    monkeypatch.setattr(seeding, "SEED_APPS", ("clients", "catalog"))
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }


def run(name="seed_demo", **options):
    output = StringIO()
    call_command(name, verbosity=0, stdout=output, stderr=output, **options)
    return output.getvalue()


def template_events():
    return AuditEvent.objects.filter(object_type="catalog.reporttemplate")


def saved_templates():
    return tuple(
        list(queryset.order_by("pk").values())
        for queryset in (
            ReportTemplate.objects.all(),
            ReportTemplateRevision.objects.all(),
            template_events(),
        )
    )


def test_fresh_sealed_demo_publishes_the_attributed_paper_shapes_preview(client):
    assert "left out" not in run()
    assert demo.is_sealed(Lab.objects.get())
    paper = ReportTemplate.objects.get()
    assert paper.code == "DEMO-PAPER" and paper.name == "Demonstration — Paper shapes"
    assert paper.is_active and paper.revision == 1
    revision = paper.revisions.get()
    supervisor = User.objects.get(username="demo_supervisor")
    event = template_events().get()
    assert revision.sequence == 1 and revision.audit_event == event
    assert revision.created_by == event.actor == supervisor
    assert revision.reason == event.reason == seed.REASON
    assert event.action == "reporttemplate.created"
    assert event.after["data_sha256"] == revision.data_sha256

    definition = templates.frozen_template(revision)
    assert (definition.protocol_name, definition.edition) == ("Paper shapes exercise", "1")
    surgical = CaseType.objects.get(code="SURG")
    assert definition.case_types == (
        templates.Reference(surgical.pk, surgical.revision, surgical.code, surgical.name),
    )
    assert definition.procedures == ()
    punch = Procedure.objects.get(code="PUNCH")
    gyn = CaseType.objects.get(code="GYN")
    assert templates.offered_template_revisions(surgical.pk).get() == revision
    assert templates.offered_template_revisions(surgical.pk, punch.pk).get() == revision
    assert not templates.offered_template_revisions(gyn.pk).exists()

    appearance, details = definition.sections
    assert (appearance.name, details.name) == ("Shape and colour", "Measurements and notes")
    shape, colours = appearance.items
    width, pattern, made = details.items
    questions = (shape, colours, width, pattern, made)
    assert tuple(item.kind for item in questions) == tuple(templates.Kind)
    assert tuple(item.required for item in questions) == (True, False, True, True, False)
    assert width.unit == "mm"
    assert tuple(option.label for option in shape.options) == ("Circle", "Triangle", "Rectangle")
    assert tuple(option.label for option in colours.options) == ("Red", "Blue", "Yellow")
    circle, triangle, _ = shape.options
    assert templates.visible_items(definition, {shape.key: circle.key}) == questions
    without_pattern = (shape, colours, width, made)
    assert templates.visible_items(definition, {}) == without_pattern
    assert templates.visible_items(definition, {shape.key: triangle.key}) == without_pattern

    client.force_login(supervisor)
    preview = client.get(reverse("catalog:report-template-detail", args=[paper.pk]))
    assert preview.status_code == 200
    body = preview.content.decode()
    for item in questions:
        assert item.question in body and item.kind.label in body
    assert "Shown only if the answer to “What shape is the paper?”" in body
    assert "is “Circle”." in body


def test_reseed_preserves_edits_and_retirement_and_reset_restores_the_example():
    run()
    before = saved_templates()
    run()
    assert saved_templates() == before

    paper = ReportTemplate.objects.get(code="DEMO-PAPER")
    supervisor = User.objects.get(username="demo_supervisor")
    changed = edit(supervisor, paper, name="Visitor paper shapes", edition="2")
    edited = saved_templates()
    run()
    assert saved_templates() == edited

    retire(supervisor, changed, reason="Visitor retirement")
    retired = saved_templates()
    run()
    assert saved_templates() == retired

    run("reset_demo", interactive=False)
    assert demo.is_sealed(Lab.objects.get())
    paper = ReportTemplate.objects.get(code="DEMO-PAPER")
    assert paper.name == "Demonstration — Paper shapes" and paper.is_active
    assert paper.revision == paper.revisions.get().sequence == 1
    assert template_events().get().reason == seed.REASON


def test_normal_setup_and_unsealed_seed_leave_the_template_catalog_empty():
    setup_lab(
        lab_name=seed_demo.DEMO_LAB_NAME,
        username="synthetic_owner",
        email="owner@example.invalid",
        password=PASSWORD,
    )
    assert CaseType.objects.filter(code="SURG").exists()
    assert saved_templates() == ([], [], [])

    run()
    assert not demo.is_sealed(Lab.objects.get())
    assert saved_templates() == ([], [], [])


def test_reseed_of_an_earlier_demo_can_add_staff_without_adding_a_template(monkeypatch):
    with monkeypatch.context() as previous:
        previous.setattr(seed, "_seed_report_template", lambda *args: None)
        previous.setattr(
            seed_demo, "ROLES", tuple(role for role in seed_demo.ROLES if role != "billing")
        )
        run()
    assert demo.is_sealed(Lab.objects.get())
    assert not User.objects.filter(username="demo_billing").exists()
    assert saved_templates() == ([], [], [])

    run()
    assert User.objects.filter(username="demo_billing").exists()
    assert saved_templates() == ([], [], [])
