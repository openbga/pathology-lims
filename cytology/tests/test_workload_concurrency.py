"""Independent database connections and real lock waits on separate cases."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from core.models import AuditEvent
from cytology.models import GynecologyScreen, Screening, WorkloadDay, WorkloadLimit
from cytology.primary import record_primary
from cytology.screening import record_screening
from histology.tests.conftest import he as he
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from . import primary_helpers as primary
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import form
from .test_primary import marked as marked
from .test_primary import offered as offered
from .test_screen_storage import direct_values
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, state
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("commit", [True, False])
@pytest.mark.parametrize("first_route", ["gynecologic", "non_gynecologic"])
def test_different_cases_and_routes_compete_for_one_remaining_slide(
    admin,
    reviewer,
    screener,
    checked_direct,
    cyto_case,
    offered,
    accessioner,
    accession_args,
    histotechnologist,
    he,
    first_route,
    commit,
):
    policy(admin, 1)
    assess(reviewer, screener, 1)
    declare(screener)
    other = primary.ready_case(
        accessioner, accession_args, screener, histotechnologist, he, parts=1
    )
    first = partial(record_primary, **primary.form(screener, other, *offered))
    second = partial(record_screening, **form(screener, cyto_case))
    if first_route == "non_gynecologic":
        first, second = second, first
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            saved = first()
            pid, waiting = submit(pool, second)
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as error:
                waiting.result(timeout=WAIT)
            assert error.value.code == "workload_exceeded"
        else:
            saved = waiting.result(timeout=WAIT)
    assert type(saved).objects.get() == saved
    assert state(screener)["slide_count"] == 1
    assert Screening.objects.count() + GynecologyScreen.objects.count() == 1
    assert (
        AuditEvent.objects.filter(
            action__in=("cytology.screened", "cytology.primary_screened")
        ).count()
        == 1
    )


@pytest.mark.parametrize("change", ["first policy", "maximum", "limit", "hours"])
def test_waiting_screen_observes_the_new_settings_and_uses_a_fresh_clock(
    admin, reviewer, screener, marked, offered, change
):
    if change != "first policy":
        policy(admin, 4)
        assess(reviewer, screener, 4)
        declare(screener)
    attempt = partial(record_primary, **primary.form(screener, marked, *offered))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "first policy":
                policy(admin)
            elif change == "maximum":
                policy(admin, 1, expected_revision=1, reason="Revised maximum.")
            elif change == "limit":
                assess(reviewer, screener, 1, expected_revision=1, reason="New limit.")
            else:
                declare(screener, "2", expected_revision=1, reason="Short day.")
            pid, waiting = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as error:
            waiting.result(timeout=WAIT)
    assert error.value.code == (
        "workload_unassessed" if change == "first policy" else "workload_exceeded"
    )
    assert not GynecologyScreen.objects.exists()


@pytest.mark.parametrize("raw", [True, False])
def test_statement_started_before_an_hours_change_cannot_use_a_backdated_declaration(
    admin, reviewer, screener, cyto_case, checked_direct, raw
):
    policy(admin)
    assess(reviewer, screener)
    if raw:
        attempt = partial(
            Screening.objects.create, **direct_values(screener, cyto_case, checked_direct)
        )
    else:
        attempt = partial(record_screening, **form(screener, cyto_case))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            User.objects.select_for_update(no_key=True).get(pk=screener.pk)
            pid, waiting = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), waiting)
            # This entry is later than an already-running INSERT. Only the
            # service starts its actual INSERT after the wait has ended.
            declaration = declare(screener)
        if raw:
            with pytest.raises(IntegrityError) as error:
                waiting.result(timeout=WAIT)
            assert error.value.__cause__.diag.constraint_name == "cytology_workload_time"
            assert not Screening.objects.exists()
        else:
            assert waiting.result(timeout=WAIT).recorded_at >= declaration.recorded_at


def test_a_concurrent_correction_cannot_fork_the_day(screener):
    first = declare(screener, "2")
    change = partial(declare, screener, "4", expected_revision=1, reason="Later entry.")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            current = declare(screener, "3", expected_revision=1, reason="Earlier entry.")
            pid, waiting = submit(pool, change)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as error:
            waiting.result(timeout=WAIT)
    assert error.value.code == "stale"
    assert WorkloadDay.objects.get(previous=first) == current


@pytest.mark.parametrize("change", ["grant", "expiry", "subject", "actor"])
def test_grant_and_both_accounts_are_checked_after_a_wait(admin, reviewer, screener, change):
    policy(admin)
    permission = reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "grant":
                reviewer.user_permissions.remove(permission)
            elif change == "expiry":
                CapabilityEnd.objects.create(
                    user=reviewer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
                )
            else:
                person = screener if change == "subject" else reviewer
                person.is_active = False
                person.save(update_fields=["is_active"])
            pid, waiting = submit(pool, assess, reviewer, screener)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError if change == "subject" else PermissionDenied):
            waiting.result(timeout=WAIT)
    assert not WorkloadLimit.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.workloadlimit").exists()


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_workload_requires_a_fresh_statement_read(level, admin):
    for error, raw in ((ValidationError, False), (DatabaseError, True)):
        with (
            pytest.raises(error, match="READ COMMITTED"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
            if raw:
                cursor.execute("SELECT cytology_hold_workload(%s, NULL)", [admin.pk])
            else:
                policy(admin)


@pytest.mark.parametrize("commit", [True, False])
def test_prepolicy_declarations_in_different_zones_wait_for_the_first_entry(
    screener, admin, settings, commit
):
    settings.TIME_ZONE = "Etc/UTC"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = declare(screener)
            # Simulate two application processes with different deployment settings.
            settings.TIME_ZONE = "America/New_York"
            pid, waiting = submit(pool, declare, admin)
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as error:
                waiting.result(timeout=WAIT)
            assert error.value.code == "workload_zone"
            assert WorkloadDay.objects.get() == first
        else:
            assert waiting.result(timeout=WAIT).zone == "America/New_York"
