"""The standalone reference-data examples belong only to a fresh sealed demonstration."""

from io import StringIO

import pytest
from django.core.management import call_command

from accounts.models import User
from catalog import seed, selectors, services
from catalog.models import (
    MarkerChoice,
    MarkerChoiceRevision,
    MarkerPanel,
    MarkerPanelMember,
    MarkerPanelRevision,
    Stain,
    StainRevision,
)
from core import demo, seeding
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def catalog_demo(settings, monkeypatch):
    # Exercise the directory and catalog independently of any downstream case workflow.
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


def saved_catalog():
    models = (
        MarkerChoice,
        MarkerChoiceRevision,
        MarkerPanel,
        MarkerPanelRevision,
        MarkerPanelMember,
        Stain,
        StainRevision,
    )
    saved = {model: list(model.objects.order_by("pk").values()) for model in models}
    saved[AuditEvent] = list(
        AuditEvent.objects.filter(object_type__startswith="catalog.").order_by("pk").values()
    )
    return saved


def check_fresh_catalog():
    assert demo.is_sealed(Lab.objects.get())
    supervisor = User.objects.get(username="demo_supervisor")
    choices = list(selectors.offered_marker_choices())
    assert [(row.code, row.name) for row in choices] == [
        ("DEMO-A", "Demonstration result A"),
        ("DEMO-B", "Demonstration result B"),
    ]
    panel = selectors.offered_marker_panels().get()
    assert panel.code == "DEMO-PAIR" and panel.name == "Demonstration marker pair"
    for row in (*choices, panel):
        assert row.sequence == 1 and row.created_by == row.audit_event.actor == supervisor
        assert row.reason == row.audit_event.reason == seed.REASON
        assert row.audit_event.action in ("markerpanel.created", "markerchoice.created")
    members = selectors.marker_panel_members(panel)
    assert [(row.position, row.stain.kind) for row in members] == [(1, "ihc"), (2, "ish")]
    for member in members:
        assert member.stain.sequence == 1
        assert member.stain_revision.data["format"] == "pl.stain-revision/1"
        assert member.stain_revision.stain.revision == 1
    assert AuditEvent.objects.filter(object_type__startswith="catalog.marker").count() == 3


def test_sealed_seed_and_reset_create_examples_once_and_reseed_preserves_edits():
    assert "left out" not in run()
    check_fresh_catalog()
    before = saved_catalog()
    run()
    assert saved_catalog() == before

    actor = User.objects.get(username="demo_supervisor")
    services.update_marker_choice(
        actor=actor,
        choice_id=MarkerChoice.objects.get(code="DEMO-A").pk,
        expected_revision=1,
        is_active=False,
        reason="Visitor retirement",
    )
    services.update_marker_panel(
        actor=actor,
        panel_id=MarkerPanel.objects.get().pk,
        expected_revision=1,
        name="Visitor example",
        reason="Visitor rename",
    )
    services.update_stain(
        actor=actor,
        stain_id=MarkerPanelMember.objects.first().stain_revision.stain_id,
        expected_revision=1,
        supplier="Visitor example",
        reason="Visitor edit",
    )
    edited = saved_catalog()
    run()
    assert saved_catalog() == edited
    assert not selectors.offered_marker_panels().exists()

    run("reset_demo", interactive=False)
    check_fresh_catalog()


def test_earlier_sealed_demo_and_visitor_codes_and_names_are_left_alone(monkeypatch):
    with monkeypatch.context() as previous:
        previous.setattr(seed, "seed_records", lambda ctx: None)
        run()
    assert demo.is_sealed(Lab.objects.get())
    before = saved_catalog()
    run()
    assert saved_catalog() == before
    assert not MarkerChoice.objects.exists() and not MarkerPanel.objects.exists()

    actor = User.objects.get(username="demo_supervisor")
    services.create_marker_choice(actor=actor, code="DEMO-A", name="Visitor wording")
    services.create_marker_choice(actor=actor, code="OWN", name="Demonstration result B")
    services.create_marker_panel(
        actor=actor,
        code="DEMO-PAIR",
        name="Visitor group",
        member_revision_ids=[selectors.offered_marker_stains().first().pk],
    )
    visitor = saved_catalog()
    run()
    assert saved_catalog() == visitor


def test_a_matching_lab_name_without_the_seal_gets_no_marker_examples():
    Lab.objects.create(pk=1, name=DEMO_LAB_NAME)
    run()
    assert not demo.is_sealed(Lab.objects.get())
    assert selectors.offered_marker_stains().exists()
    assert not MarkerChoice.objects.exists() and not MarkerPanel.objects.exists()
    assert not AuditEvent.objects.filter(object_type__startswith="catalog.marker").exists()
