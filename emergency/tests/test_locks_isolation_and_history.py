"""Normal history display, reversal protection, and supported isolation levels."""

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.acting import hold_actor
from core.models import AccessCapacity, AccessKind, AccessRecord
from emergency import access, services
from emergency.models import EmergencySettings, EmergencyUse
from emergency.tests.conftest import name_reveal


@pytest.mark.django_db(transaction=True)
def test_use_lock_covers_recording_the_read_that_a_reviewer_will_examine(
    client, user_with_emergency, a_case, make_use
):
    # Observe one authorized request. No concurrent reader, end or review is needed.
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    url = name_reveal(a_case)
    with CaptureQueriesContext(connection) as captured:
        response = client.post(url)
    assert response.status_code == 200
    assert AccessRecord.objects.filter(emergency_use_id=use.pk).count() == 1
    queries = [item["sql"] for item in captured]
    lock_at = next(
        i
        for i, sql in enumerate(queries)
        if "FOR SHARE" in sql and '"emergency_emergencyuse"' in sql
    )
    history_at = next(
        i for i, sql in enumerate(queries) if sql.startswith('INSERT INTO "core_accessrecord"')
    )
    assert history_at > lock_at
    assert "COMMIT" not in queries[lock_at:history_at], (
        "The use lock has already been released when the read is recorded."
    )


def test_security_history_gives_previous_and_new_settings(client, reviewer, lab_settings):
    services.save_settings(
        actor=reviewer,
        minutes=45,
        notify_roles=["supervisor"],
        reasons=lab_settings.reasons,
        expected_revision=lab_settings.revision,
        reason="Allow time for shift handover.",
    )
    client.force_login(reviewer)
    response = client.get(reverse("security-settings"))
    (event,) = [e for e in response.context["history"] if e.action == services.SETTINGS_CHANGED]
    assert event.before["minutes"] == 30 and event.after["minutes"] == 45
    assert "45 minutes" in event.detail and "30 minutes" in event.detail, event.detail


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_locked_read_decision_requires_a_current_snapshot(user_with_emergency, a_case, level):
    # There is no active use and no confidential field is opened.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        actor = hold_actor(user_with_emergency)
        with pytest.raises(RuntimeError, match="(?i)read committed"):
            access.locked_grant(actor, a_case.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_four_write_services_reject_an_unsupported_isolation(
    user_with_emergency, reviewer, lab_settings, a_case, level
):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        calls = [
            (
                services.start,
                dict(
                    actor=user_with_emergency,
                    case_id=a_case.pk,
                    reason=lab_settings.reasons[0],
                    explanation="An urgent exercise.",
                    settings_revision=1,
                ),
            ),
            (services.end, dict(actor=user_with_emergency, use_id=1)),
            (
                services.record_review,
                dict(actor=reviewer, use_id=1, outcome="appropriate", note="Checked.", shown=""),
            ),
            (
                services.save_settings,
                dict(
                    actor=reviewer,
                    minutes=45,
                    expected_revision=1,
                    reason="Exercise.",
                    notify_roles=["admin"],
                    reasons=lab_settings.reasons,
                ),
            ),
        ]
        for service, kwargs in calls:
            with pytest.raises(RuntimeError, match="READ COMMITTED"):
                service(**kwargs)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["last-role", "capability", "deactivation"])
def test_waiting_start_observes_the_completed_account_change(
    change, user_with_emergency, a_case, lab_settings
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.core.exceptions import PermissionDenied
    from django.db import connections

    from accounts.acting import close_access
    from emergency.tests.conftest import emergency_permission

    reaching_gate = Event()

    def observe_gate(execute, sql, params, many, context):
        if "pg_advisory_xact_lock_shared" in sql:
            reaching_gate.set()
        return execute(sql, params, many, context)

    def begin():
        try:
            with connection.execute_wrapper(observe_gate), pytest.raises(PermissionDenied):
                services.start(
                    actor=user_with_emergency,
                    case_id=a_case.pk,
                    settings_revision=lab_settings.revision,
                    reason=lab_settings.reasons[0],
                    explanation="Synthetic exercise while an account change is being saved.",
                )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            close_access([user_with_emergency.pk])
            waiting = executor.submit(begin)
            assert reaching_gate.wait(timeout=15)
            if change == "last-role":
                user_with_emergency.groups.clear()
            elif change == "capability":
                user_with_emergency.user_permissions.remove(emergency_permission())
            else:
                type(user_with_emergency).objects.filter(pk=user_with_emergency.pk).update(
                    is_active=False
                )
        waiting.result(timeout=20)
    assert not EmergencyUse.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_real_reverse_commands_preserve_populated_history(
    user_with_emergency, a_case, patient, make_use
):
    from io import StringIO

    assert connection.settings_dict["NAME"].startswith("test_")  # a disposable test database
    use = make_use(user_with_emergency, a_case, over=True)
    row = AccessRecord.objects.create(
        account_id=user_with_emergency.pk,
        capacity=AccessCapacity.LABORATORY,
        kind=AccessKind.REVEALED,
        object_type="patients.patient",
        object_id=str(patient.pk),
        emergency_use_id=use.pk,
    )
    try:
        for app, version in [("emergency", "0001"), ("core", "0003")]:
            with pytest.raises(DatabaseError, match="stays applied"):
                call_command("migrate", app, version, stdout=StringIO(), interactive=False)
    finally:
        # Every app's latest: Django unapplies each migration in its own transaction, so a later
        # migration (emergency.0003, or the apps that depend on core, reports among them) unapplied
        # before the guard refuses stays unapplied unless it is applied again here.
        call_command("migrate", stdout=StringIO(), interactive=False)
    assert EmergencyUse.objects.filter(pk=use.pk).exists()
    assert AccessRecord.objects.get(pk=row.pk).emergency_use_id == use.pk
    assert not EmergencySettings.objects.exists()
