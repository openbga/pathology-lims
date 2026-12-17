"""Only a sealed demonstration gets sample amendment categories."""

import secrets

import pytest
from django.core.management import call_command

from accounts.models import User
from accounts.setup import setup_lab
from catalog.services import create_amendment_category, update_amendment_category
from core import demo
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab
from core.seeding import SeedContext
from reports import seed
from reports.models import (
    AmendmentCategory,
    AmendmentCategoryRevision,
    AmendmentDraft,
    ReportVersion,
)

pytestmark = pytest.mark.django_db


def test_lab_setup_ships_no_amendment_categories(make_user):
    setup_lab(
        lab_name=DEMO_LAB_NAME,
        username="amendment_fixture_owner",
        email="amendments@example.invalid",
        password=secrets.token_urlsafe(24),
    )
    assert not demo.is_sealed(Lab.objects.get())
    assert not AmendmentCategory.objects.exists()
    assert not AmendmentCategoryRevision.objects.exists()

    make_user("demo_supervisor", "supervisor")
    seed.seed_setup(SeedContext(password=""))
    assert not AmendmentCategory.objects.exists()


def assert_seeded_categories():
    assert demo.is_sealed(Lab.objects.get())
    assert set(AmendmentCategory.objects.values_list("code", "name")) == set(
        seed.AMENDMENT_CATEGORIES
    )
    assert set(AmendmentCategoryRevision.objects.values_list("code", "name", "revision")) == {
        (code, name, 1) for code, name in seed.AMENDMENT_CATEGORIES
    }
    assert AmendmentCategory.objects.filter(is_active=False).count() == 0
    added = AuditEvent.objects.filter(object_type="reports.amendmentcategory")
    assert added.count() == len(seed.AMENDMENT_CATEGORIES)
    assert set(added.values_list("action", "actor__username", "reason")) == {
        ("amendmentcategory.created", "demo_supervisor", "Demonstration seed")
    }
    assert not ReportVersion.objects.exists()
    assert not AmendmentDraft.objects.exists()


def test_demo_seed_preserves_visitor_changes_and_reset_reloads_unsigned_examples(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", verbosity=0)
    assert_seeded_categories()

    supervisor = User.objects.get(username="demo_supervisor")
    changed = AmendmentCategory.objects.get(code="DEMO-DIAGNOSIS")
    update_amendment_category(
        actor=supervisor,
        category_id=changed.pk,
        expected_revision=changed.revision,
        name="Diagnostic wording corrected",
        is_active=False,
        reason="Use a different category after the demonstration.",
    )
    create_amendment_category(actor=supervisor, code="VISITOR", name="Site description corrected")
    before = list(AmendmentCategory.objects.order_by("pk").values())
    history = list(AmendmentCategoryRevision.objects.values())
    audit_count = AuditEvent.objects.filter(object_type="reports.amendmentcategory").count()
    call_command("seed_demo", verbosity=0)
    assert list(AmendmentCategory.objects.order_by("pk").values()) == before
    assert list(AmendmentCategoryRevision.objects.values()) == history
    assert AuditEvent.objects.filter(object_type="reports.amendmentcategory").count() == audit_count
    assert not ReportVersion.objects.exists()
    assert not AmendmentDraft.objects.exists()

    call_command("reset_demo", interactive=False, verbosity=0)
    assert_seeded_categories()
