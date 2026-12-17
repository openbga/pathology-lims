"""Candidate migrations, setup and demonstration commands on pytest's disposable database."""

from io import StringIO

import pytest
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from cases.tests.conftest import PASSWORD
from core.models import AccessRecord, Lab
from emergency.models import EmergencyReview, EmergencySettings, EmergencyUse, EmergencyUseEnd


@pytest.mark.django_db(transaction=True)
def test_populated_predecessor_upgrades_and_setup_can_run_twice():
    assert connection.settings_dict["NAME"].startswith("test_")  # a disposable test database
    packages = [("emergency", "zero"), ("core", "0003"), ("accounts", "0003")]
    output = StringIO()
    try:
        for package, version in packages:
            call_command("migrate", package, version, interactive=False, stdout=output)
        historical = (
            MigrationExecutor(connection)._create_project_state(with_applied_migrations=True).apps
        )
        reader = historical.get_model("accounts", "User").objects.create(
            username="synthetic-reader"
        )
        row = historical.get_model("core", "AccessRecord").objects.create(
            account_id=reader.pk,
            capacity="laboratory",
            kind="record",
            object_type="patients.patient",
            object_id="57",
            request_ref="review-upgrade",
        )
        historical.get_model("core", "Lab").objects.create(pk=1, name="Synthetic Review Laboratory")
    finally:
        call_command("migrate", interactive=False, stdout=output)
    assert AccessRecord.objects.get(pk=row.pk).emergency_use_id is None
    assert User.objects.get(pk=reader.pk).username == "synthetic-reader"
    assert Permission.objects.filter(
        codename="use_emergency_access", content_type__app_label="accounts"
    ).exists()
    for _ in range(2):
        call_command(
            "setup_lab",
            lab_name="Synthetic Review Laboratory",
            admin_username="synthetic-reader",
            role=["admin"],
            stdout=output,
        )
    assert Lab.objects.get().name == "Synthetic Review Laboratory"
    assert not EmergencySettings.objects.exists()
    assert not User.objects.filter(user_permissions__codename="use_emergency_access").exists()


@pytest.mark.django_db(transaction=True)
def test_demo_seed_reseed_reset(monkeypatch):
    assert connection.settings_dict["NAME"].startswith("test_")  # a disposable test database
    output = StringIO()
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    histories = []
    for command in ["seed_demo", "seed_demo", "reset_demo"]:
        options = {"interactive": False} if command == "reset_demo" else {}
        call_command(command, stdout=output, **options)
        assert EmergencySettings.objects.get().is_demonstration
        assert EmergencyUse.objects.filter(is_demonstration=True).count() == 2
        assert EmergencyUseEnd.objects.count() == 1
        assert EmergencyReview.objects.filter(is_demonstration=True).count() == 1
        assert (
            User.objects.get(username="demo_billing")
            .user_permissions.filter(codename="use_emergency_access")
            .exists()
        )
        histories.append(list(EmergencyUse.objects.order_by("pk").values_list("pk", "started_at")))
    assert histories[0] == histories[1]
