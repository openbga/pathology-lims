"""Only a new outside custody place can become the demonstration referral laboratory."""

import secrets

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command

from accounts.models import User
from accounts.setup import setup_lab
from core import demo, seeding
from core.management.commands import seed_demo
from core.models import AuditEvent, Lab
from custody import seed as custody_seed
from custody.models import Location, LocationKind
from custody.tests.helpers import edit, location
from referrals import directory, seed
from referrals.models import Laboratory, LaboratoryRevision

pytestmark = pytest.mark.django_db


@pytest.fixture
def demo_passwords(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", secrets.token_urlsafe(24))


def test_fresh_seed_offers_an_attributed_laboratory_and_leaves_a_selectable_place(
    demo_passwords, monkeypatch
):
    handoffs = []

    def capture_seed(ctx):
        seeding.run_seed(ctx)
        handoffs.append(ctx.created.get("referrals", {}))

    monkeypatch.setattr(seed_demo, "run_seed", capture_seed)
    call_command("seed_demo", verbosity=0)

    assert demo.is_sealed(Lab.objects.get())
    supervisor = User.objects.get(username="demo_supervisor")
    technician = User.objects.get(username="demo_histotechnologist")
    portal = User.objects.get(username="demo_client")
    laboratory = Laboratory.objects.get()
    first = laboratory.revisions.get()
    place = laboratory.location
    assert handoffs == [{seed.DEMO_LABORATORY_CODE: laboratory}]
    assert laboratory.code == seed.DEMO_LABORATORY_CODE
    assert first.name == "Demo Kestrel Quay Reference Laboratory"
    assert first.address == "Unit 4, 19 Wren Quay\nKestrel Reach, Example Territory\nExampleland"
    assert first.revision == 1 and first.is_active
    assert first.location_revision == place.revisions.get()
    assert place.code == seed.DEMO_LOCATION_CODE
    assert place.kind == LocationKind.EXTERNAL and place.is_active
    assert first.actor == supervisor and first.audit_event.actor == supervisor
    assert first.audit_event.action == directory.CREATED
    assert first.audit_event.after["location_revision"] == first.location_revision_id
    assert directory.laboratories(supervisor).get() == laboratory
    assert directory.offered(technician).get() == first
    selectable = directory.external_locations(supervisor).get()
    assert selectable.code == seed.DEMO_SELECTABLE_LOCATION_CODE
    with pytest.raises(PermissionDenied):
        directory.external_locations(technician)
    with pytest.raises(PermissionDenied):
        directory.offered(portal)

    retired = directory.update_laboratory(
        actor=supervisor,
        laboratory_id=laboratory.pk,
        expected_revision=1,
        name="Demo Kestrel Quay Reference Laboratory (retired)",
        address=first.address,
        location_revision_id=first.location_revision_id,
        is_active=False,
        reason="This demonstration laboratory no longer receives referrals.",
    )
    edited = edit(supervisor, place, name="Demo Kestrel Quay receiving depot")
    before = list(LaboratoryRevision.objects.values())
    call_command("seed_demo", verbosity=0)

    assert handoffs == [{seed.DEMO_LABORATORY_CODE: laboratory}, {}]
    stored = directory.laboratories(supervisor).get()
    assert stored.pk == retired.pk and stored.name == retired.name
    assert stored.needs_review and not stored.is_active
    assert stored.location == edited and stored.location.name == edited.name
    assert not directory.offered(supervisor).exists()
    assert list(LaboratoryRevision.objects.values()) == before
    assert directory.external_locations(supervisor).get() == selectable


def test_reseed_leaves_a_previously_seeded_outside_place_unregistered(demo_passwords, monkeypatch):
    with monkeypatch.context() as prior_version:
        prior_version.setattr(
            seeding, "SEED_APPS", tuple(app for app in seeding.SEED_APPS if app != "referrals")
        )
        call_command("seed_demo", verbosity=0)

    place = Location.objects.get(code=seed.DEMO_LOCATION_CODE)
    first = place.revisions.get()
    assert demo.is_sealed(Lab.objects.get())
    call_command("seed_demo", verbosity=0)
    assert not Laboratory.objects.exists()
    assert not Location.objects.filter(code=seed.DEMO_SELECTABLE_LOCATION_CODE).exists()
    assert place.revisions.get() == first


def test_seed_skips_a_laboratory_set_up_under_the_demo_name(demo_passwords):
    setup_lab(
        lab_name=seed_demo.DEMO_LAB_NAME,
        username="example_owner",
        email="owner@example.invalid",
        password=secrets.token_urlsafe(24),
    )
    call_command("seed_demo", verbosity=0)
    assert not demo.is_sealed(Lab.objects.get())
    assert Location.objects.filter(code=seed.DEMO_LOCATION_CODE).exists()
    assert not Laboratory.objects.exists()
    assert not Location.objects.filter(code=seed.DEMO_SELECTABLE_LOCATION_CODE).exists()


@pytest.mark.parametrize("change", [{"name": "Demo site changed"}, {"is_active": False}])
def test_seed_skips_a_fresh_place_changed_before_review(demo_passwords, monkeypatch, change):
    seed_custody_setup = custody_seed.seed_setup

    def changed_custody_setup(ctx):
        seed_custody_setup(ctx)
        actor = User.objects.get(username="demo_supervisor")
        edit(actor, ctx.created["custody"][seed.DEMO_LOCATION_CODE], **change)

    monkeypatch.setattr(custody_seed, "seed_setup", changed_custody_setup)
    call_command("seed_demo", verbosity=0)

    assert Location.objects.get(code=seed.DEMO_LOCATION_CODE).revision == 2
    assert not Laboratory.objects.exists()
    assert not Location.objects.filter(code=seed.DEMO_SELECTABLE_LOCATION_CODE).exists()


def test_a_selectable_location_code_collision_rolls_back_the_registration(
    demo_passwords, monkeypatch
):
    seed_custody_setup = custody_seed.seed_setup

    def collision_custody_setup(ctx):
        seed_custody_setup(ctx)
        actor = User.objects.get(username="demo_supervisor")
        location(actor, code=seed.DEMO_SELECTABLE_LOCATION_CODE)

    monkeypatch.setattr(custody_seed, "seed_setup", collision_custody_setup)
    call_command("seed_demo", verbosity=0)

    existing = Location.objects.get(code=seed.DEMO_SELECTABLE_LOCATION_CODE)
    assert existing.revision == 1 and existing.kind == LocationKind.BENCH
    assert not Laboratory.objects.exists()
    assert not LaboratoryRevision.objects.exists()
    assert not AuditEvent.objects.filter(action=directory.CREATED).exists()
