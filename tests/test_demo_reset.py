"""`reset_demo`: a public demonstration returns to the seed's state, and nothing else is erased."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.models import User
from cases.days import laboratory_date
from cases.seed import DEMO_NONGYN_CASE, demo_cases
from clients.models import Client, ClientContact
from core.announcements import announcements_for, save_announcement, withdraw_announcement
from core.models import Announcement, AuditEvent, Lab
from cytology.models import (
    PartRecord,
    RescreenDraw,
    RescreenPolicy,
    RescreenResult,
    Screening,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from cytology.screening import preparations, record_screening
from cytology.workload import declare_day

pytestmark = pytest.mark.django_db

SHARED = "synthetic-test-password-only"
ADMIN_ONLY = "separate-admin-password-only"


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", announce_accounts=True, verbosity=0)


def state():
    return {
        "lab": list(Lab.objects.values_list("name", flat=True)),
        "accounts": sorted(User.objects.values_list("username", "credentials_locked")),
        "clients": sorted(Client.objects.values_list("account_number", "name", "is_active")),
        "contacts": ClientContact.objects.count(),
        "audit": sorted(AuditEvent.objects.values_list("action", flat=True)),
        "announcements": list(Announcement.objects.values_list("title", "withdrawn_at")),
        "cytology": (PartRecord.objects.count(), Screening.objects.count()),
        "rescreening": (
            list(RescreenPolicy.objects.values_list("percent", flat=True)),
            list(RescreenDraw.objects.values_list("members", "quota")),
            sorted(
                RescreenResult.objects.values_list(
                    "case__submitter_reference", "recorded_by__username", "interpretation__code"
                )
            ),
        ),
        "workload": (
            list(WorkloadPolicy.objects.values_list("maximum", "review_months")),
            sorted(WorkloadLimit.objects.values_list("user__username", "limit")),
            sorted(WorkloadDay.objects.values_list("user__username", "hours", "note")),
        ),
    }


def reset(**options):
    call_command("reset_demo", interactive=False, announce_accounts=True, verbosity=0, **options)


def test_reset_returns_a_used_demo_to_the_seed_state(demo):
    seeded = state()
    assert seeded["contacts"] and seeded["audit"]  # history the row triggers protect
    assert seeded["cytology"] == (1, 1)
    assert seeded["rescreening"] == (
        [10],
        [(3, 1)],
        [
            ("DEMO-REQ-022", "demo_supervisor", "DEMO-II"),
            ("DEMO-REQ-024", "demo_supervisor", "DEMO-I"),
        ],
    )

    # A day of visitors: a changed password, a stray account, announcements withdrawn and added.
    technician = User.objects.get(username="demo_histotechnologist")
    technician.set_password("changed-by-a-visitor")
    technician.save()
    Client.objects.create(name="Example Visitor Clinic", account_number="VISIT")
    User.objects.create_user("visitor", "visitor@example.invalid", "left-behind-password")
    admin = User.objects.get(username="demo_admin")
    withdraw_announcement(actor=admin, pk=Announcement.objects.get().pk)
    save_announcement(
        actor=admin, instance=Announcement(title="Left behind", body="x", show_on_sign_in=True)
    )
    case = demo_cases((DEMO_NONGYN_CASE,))[DEMO_NONGYN_CASE]
    screener = User.objects.get(username="demo_cytotechnologist")
    (pending,) = (row for row in preparations(screener, case.pk) if row.pending)
    record_screening(
        actor=screener, case_id=case.pk, block_id=pending.block_id, evidence=pending.evidence
    )
    assert Screening.objects.count() == 2
    declare_day(
        actor=screener,
        day=WorkloadDay.objects.get(user=screener).day,
        hours=Decimal("4.00"),
        expected_revision=1,
        reason="Synthetic visitor correction.",
    )

    reset()
    assert state() == seeded
    restored_hours = list(WorkloadDay.objects.all())
    assert len(restored_hours) == 2
    assert all(hours.day == laboratory_date(hours.recorded_at) for hours in restored_hours)
    case = demo_cases((DEMO_NONGYN_CASE,))[DEMO_NONGYN_CASE]
    screener = User.objects.get(username="demo_cytotechnologist")
    assert [row.code for row in preparations(screener, case.pk) if row.pending] == ["A1"]
    assert User.objects.get(username="demo_histotechnologist").check_password(SHARED)
    assert User.objects.get(username="demo_admin").check_password(ADMIN_ONLY)
    assert [a.title for a in announcements_for(AnonymousUser())] == ["Demo accounts"]
    assert Client.objects.order_by("pk").first().pk == 1  # identity columns restart too


def test_reset_is_refused_outside_an_opted_in_demonstration(demo, monkeypatch):
    seeded = state()

    monkeypatch.setenv("ALLOW_DEMO_RESET", "false")
    with pytest.raises(CommandError, match="ALLOW_DEMO_RESET"):
        reset()
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")

    with patch("builtins.input", return_value="yes"), pytest.raises(CommandError, match="cancel"):
        call_command("reset_demo", announce_accounts=True, verbosity=0)

    # A failed seed rolls the erase back: the demonstration stays as it was.
    monkeypatch.setenv("DEMO_PASSWORD", "too-short")
    with pytest.raises(CommandError, match="DEMO_PASSWORD"):
        reset()
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    assert state() == seeded

    with patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=[1]):
        with pytest.raises(CommandError, match="migrations the database lacks"):
            reset()

    Lab.objects.update(name="Renamed Example Laboratory")
    with pytest.raises(CommandError, match="Renamed Example Laboratory"):
        reset()
    Lab.objects.all().delete()
    with pytest.raises(CommandError, match="no demonstration laboratory"):
        reset()
    assert User.objects.count() == len(seeded["accounts"])
    assert AuditEvent.objects.count() == len(seeded["audit"])
