"""Upgrade and operator-history edge cases in the isolated synthetic database."""

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd
from core.models import AuditEvent
from emergency import services
from emergency.tests.conftest import emergency_permission


@pytest.mark.django_db(transaction=True)
def test_unapply_and_reapply_of_accounts_removes_only_the_new_grants(make_user):
    assert connection.settings_dict["NAME"].startswith("test_")  # a disposable test database
    person = make_user("practice-holder", "billing", grant=True)
    permission = emergency_permission()
    group = Group.objects.get(name="billing")
    person.user_permissions.add(permission)
    group.permissions.add(permission)
    with transaction.atomic():
        CapabilityEnd.objects.create(
            user=person, permission=permission, ends_at=timezone.now() + timedelta(days=2)
        )
    out = StringIO()
    try:
        call_command("migrate", "accounts", "0003", interactive=False, stdout=out)
        assert person.user_permissions.filter(codename="view_patient_information").exists()
        assert not CapabilityEnd.objects.filter(user=person).exists()
    finally:
        call_command("migrate", interactive=False, stdout=out)
    assert emergency_permission()
    assert not person.user_permissions.filter(codename="use_emergency_access").exists()
    assert not group.permissions.filter(codename="use_emergency_access").exists()


def test_adoption_of_demonstration_values_records_what_changed(reviewer, db):
    previous = services.seed_demonstration_settings(
        actor=reviewer, minutes=60, notify_roles=["admin"], reasons=["Exercise"]
    )
    result = services.save_settings(
        actor=reviewer,
        minutes=previous.minutes,
        notify_roles=previous.notify_roles,
        reasons=previous.reasons,
        expected_revision=previous.revision,
        reason="Adopt this policy for the simulated laboratory.",
    )
    assert previous.is_demonstration and not result.is_demonstration
    event = AuditEvent.objects.get(reason="Adopt this policy for the simulated laboratory.")
    assert event.before != event.after, (
        "The adoption changed the record but its audit values are identical."
    )
