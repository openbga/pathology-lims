"""Apply and reverse only the workload migration, with real prior history."""

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from cytology.models import (
    GynecologyScreen,
    GynecologyScreenSlide,
    Screening,
    ScreeningSlide,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from histology.tests.conftest import he as he

from .primary_helpers import screen as primary
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import screen
from .test_primary import marked as marked
from .test_primary import offered as offered
from .workload_helpers import admin as admin
from .workload_helpers import declare, policy, state

pytestmark = pytest.mark.django_db(transaction=True)
BEFORE = [("cytology", "0006_primary")]
CURRENT = ("cytology", "0007_workload")


def test_empty_upgrade_and_reversal_supply_no_workload_history():
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT to_regclass('cytology_workloadpolicy'),
                          to_regclass('cytology_workload_slides'),
                          to_regprocedure('cytology_workload_state(bigint, timestamptz)'),
                          to_regclass('cytology_primary_workload'),
                          to_regclass('cytology_screen_workload')"""
            )
            assert cursor.fetchone() == (None,) * 5
    finally:
        MigrationExecutor(connection).migrate(heads)
    assert not any(model.objects.exists() for model in (WorkloadPolicy, WorkloadDay, WorkloadLimit))
    assert not AuditEvent.objects.filter(object_type__startswith="cytology.workload").exists()


def test_populated_upgrade_preserves_both_routes_and_enforces_the_first_policy(
    screener, cyto_case, checked_direct, marked, offered, admin
):
    screen(screener, cyto_case)
    primary(screener, marked, *offered)
    prior = [Screening, ScreeningSlide, GynecologyScreen, GynecologyScreenSlide, AuditEvent]

    def archive():
        return [list(model.objects.order_by("pk").values()) for model in prior]

    expected = archive()
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        assert archive() == expected
        assert WorkloadPolicy._meta.db_table not in connection.introspection.table_names()
    finally:
        MigrationExecutor(connection).migrate(heads)
    assert archive() == expected
    assert state(screener)["slide_count"] == 3 and state(screener)["maximum"] is None
    policy(admin, 2)
    assert state(screener)["slide_count"] == 3 and state(screener)["allowance"] is None


@pytest.mark.parametrize("kind", ["policy", "day", "audit only"])
def test_reversal_never_discards_history_or_an_unlinked_audit(kind, admin, screener):
    if kind == "policy":
        retained = policy(admin)
    elif kind == "day":
        retained = declare(screener)
    else:
        retained = AuditEvent.objects.create(
            actor=admin,
            object_type="cytology.workloadlimit",
            action="cytology.workloadlimit",
            object_id="1",
        )
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0007"):
            executor.migrate(BEFORE)
        assert CURRENT in MigrationExecutor(connection).loader.applied_migrations
        assert type(retained).objects.get(pk=retained.pk) == retained
    finally:
        MigrationExecutor(connection).migrate(heads)
