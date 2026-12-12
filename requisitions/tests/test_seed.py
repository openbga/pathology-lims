"""Setup, demonstration and reset use the same editable reasons and audited changes."""

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from cases.seed import demo_cases
from clients.models import PortalAccess
from core import demo, lab_profile
from core.management.commands.seed_demo import DEMO_ORAL_LIMIT_DAYS
from core.models import AuditEvent, Lab
from core.seeding import SeedContext
from reports.models import ReportVersion
from requisitions import seed, selectors, starter
from requisitions.models import Contact, Decision, Deficiency, DeficiencyReason, OralRequest

pytestmark = pytest.mark.django_db


def test_setup_adds_the_starters_once_without_a_work_target():
    setup_lab(
        lab_name="Example Synthetic Laboratory",
        username="synthetic_owner",
        email="owner@example.invalid",
        password="Review-only-fixture-44",
    )
    assert not setup_lab(username="synthetic_owner").changed
    assert set(DeficiencyReason.objects.values_list("code", "name")) == set(starter.REASONS)
    assert Lab.objects.get().oral_authorization_limit_days is None
    assert not Deficiency.objects.exists() and not OralRequest.objects.exists()


def test_seed_never_confers_catalog_authority_or_a_limit_on_unsealed_labs(monkeypatch, make_user):
    actor = make_user("demo_supervisor", "billing")
    ctx = SeedContext(password="")
    seed.seed_setup(ctx)
    assert not DeficiencyReason.objects.exists()
    actor.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    seed.seed_setup(ctx)
    assert not starter.pending()
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)
    lab = Lab.objects.get()
    assert not demo.is_sealed(lab)
    assert lab.oral_authorization_limit_days is None


def check_examples():
    worker = User.objects.get(username="demo_client_services")
    cases = demo_cases([seed.CASE_HOLD, seed.PART_HOLD, "DEMO-REQ-003"])
    grant = PortalAccess.objects.get(user__username="demo_client_site")
    assert grant.sites.filter(pk=cases[seed.CASE_HOLD].site_id).exists()
    assert cases[seed.PART_HOLD].client_id == User.objects.get(username="demo_client").client_id
    assert not Deficiency.objects.filter(case=cases["DEMO-REQ-003"]).exists()
    assert not ReportVersion.objects.exists()
    assert not starter.pending()
    assert DeficiencyReason.objects.count() == len(starter.REASONS)
    assert Deficiency.objects.count() == 4 and Decision.objects.count() == 1
    assert Contact.objects.count() == 3 and OralRequest.objects.count() == 2
    assert selectors.open_deficiencies(worker).count() == 3
    assert set(selectors.held_cases(worker).values_list("pk", flat=True)) == {
        cases[seed.CASE_HOLD].pk,
        cases[seed.PART_HOLD].pk,
    }
    assert Lab.objects.get().oral_authorization_limit_days == DEMO_ORAL_LIMIT_DAYS
    assert (
        AuditEvent.objects.get(action=lab_profile.ORAL_LIMIT_ACTION).actor.username == "demo_admin"
    )
    assert all(issue.raised_by_id == worker.pk for issue in Deficiency.objects.all())


def test_demo_holds_authorizations_and_reset_are_attributed_and_idempotent(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", verbosity=0)
    check_examples()
    admin = User.objects.get(username="demo_admin")
    client.force_login(admin)
    for url in (
        reverse("lab-profile"),
        reverse("requisitions:oral-requests"),
        reverse("dashboard", query={"role": "client_services"}),
    ):
        response = client.get(url)
        assert b"1 day (demonstration value)" in response.content
    figures = {item["key"]: item for item in response.context["figures"]}
    for key, count in (("open_deficiencies", 3), ("oral_requests_past_limit", 1)):
        assert figures[key]["count"] == figures[key]["demonstration"] == count
    held = client.get(reverse("dashboard"), {"role": "supervisor"})
    item = next(row for row in held.context["figures"] if row["key"] == "requisition_holds")
    assert item["count"] == item["demonstration"] == 2
    before = list(Deficiency.objects.values_list("pk", flat=True))
    lab_profile.save_oral_authorization_limit(actor=admin, days=None, reason="Clear work target.")
    call_command("seed_demo", verbosity=0)
    assert Lab.objects.get().oral_authorization_limit_days is None
    assert list(Deficiency.objects.values_list("pk", flat=True)) == before
    assert Contact.objects.count() == 3 and OralRequest.objects.count() == 2
    call_command("reset_demo", interactive=False, verbosity=0)
    check_examples()
