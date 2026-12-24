"""Upgrade to selection without assigning privileges or revisiting issued originals."""

import pytest
from django.contrib.auth.models import Permission
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cases.tests.test_correction_services import cancel
from core.models import AuditEvent
from cytology.models import (
    GynecologyScreen,
    GynecologyScreenSlide,
    RescreenDraw,
    RescreenEnrollment,
    RescreenMark,
    RescreenPolicy,
    RescreenResult,
)
from cytology.permissions import can_rescreen
from cytology.rescreen import rescreen_state
from histology.tests.conftest import he as he
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import lab as lab
from reports.tests.gynecology_helpers import before_remote_sites, issue_before_rescreen
from reports.tests.test_review_round1_storage import archive, migrate, restore_release

from .primary_helpers import choices, grant, screen
from .rescreen_helpers import authorize, configure
from .test_primary import offered as offered
from .test_rescreen_selection import new_case as new_case
from .workload_helpers import admin as admin
from .workload_helpers import state

pytestmark = pytest.mark.django_db(transaction=True)


def test_upgrade_selects_all_open_prior_negatives_once_without_editing_history(
    lab, synthetic_pdf, admin, screener, supervisor, accessioner, new_case, offered
):
    grant(supervisor, screener)
    issued, replaced, voided, current, cancelled, untouched = [new_case() for _ in range(6)]
    alternative = choices(supervisor, suffix="B", is_negative=False, allow_release=False)
    screen(screener, issued, *offered)
    first = screen(screener, replaced, *offered)
    screen(screener, replaced, *alternative, action="correct", reason="Updated example.")
    screen(screener, voided, *offered)
    screen(screener, voided, action="void", reason="Withdrawn example.")
    screen(screener, current, *offered)
    screen(screener, cancelled, *offered)
    cancel(accessioner, cancelled)
    screen(screener, untouched, *alternative)
    with restore_release():
        made, _ = issue_before_rescreen(screener, issued)
        assert RescreenPolicy._meta.db_table not in connection.introspection.table_names()
        with before_remote_sites():
            original = archive(
                GynecologyScreen, GynecologyScreenSlide, ReportVersion, ReportFile, AuditEvent
            )
        counted = state(screener)["slide_count"]
    assert archive(*original) == original
    assert not RescreenPolicy.objects.exists() and not RescreenEnrollment.objects.exists()
    assert not can_rescreen(admin) and not can_rescreen(screener)
    assert all(rescreen_state(c.pk).stage == "setup" for c in (replaced, current, voided))
    assert rescreen_state(untouched.pk).route == "confirmation"
    configure(admin, 10)
    assert not RescreenMark.objects.exists() and not RescreenResult.objects.exists()
    assert set(RescreenEnrollment.objects.values_list("case_id", flat=True)) == {
        replaced.pk,
        current.pk,
        voided.pk,
    }
    assert RescreenEnrollment.objects.get(case=replaced).primary == first
    group = RescreenDraw.objects.get()
    assert group.members == 3 and group.cause == "setup"
    assert set(group.ranking) == set(group.mandatory) and group.quota == 1
    assert all(rescreen_state(c.pk).stage == "waiting" for c in (replaced, current))
    assert rescreen_state(voided.pk).stage == "screen"
    assert rescreen_state(voided.pk).selected_at == group.recorded_at
    assert state(screener)["slide_count"] == counted
    assert ReportVersion.objects.get().pk == made.pk
    for model in (GynecologyScreen, GynecologyScreenSlide, ReportVersion, ReportFile):
        assert archive(model)[model] == original[model]


def test_reverse_reapply_removes_direct_and_group_grants_without_activating_policy(admin, screener):
    authorize(screener)
    grant = Permission.objects.get(
        codename=RESCREEN_CYTOLOGY_CAPABILITY, content_type__app_label="accounts"
    )
    group = admin.groups.get()
    group.permissions.add(grant)
    assert can_rescreen(admin) and can_rescreen(screener)
    with restore_release():
        migrate(("accounts", "0007_supervise_cytology"))
        assert not Permission.objects.filter(codename=RESCREEN_CYTOLOGY_CAPABILITY).exists()
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regprocedure('cytology_rescreen_state(bigint)')")
            assert cursor.fetchone()[0] is None
    assert Permission.objects.filter(codename=RESCREEN_CYTOLOGY_CAPABILITY).exists()
    assert not can_rescreen(admin) and not can_rescreen(screener)
    assert not RescreenPolicy.objects.exists()


@pytest.mark.parametrize("audit_only", [True, False])
def test_reversal_preserves_history_and_even_an_unlinked_audit(admin, audit_only):
    authorize(admin)
    if audit_only:
        saved = AuditEvent.objects.create(
            actor=admin,
            action="cytology.rescreenresult",
            object_type="cytology.rescreenresult",
            object_id="1",
        )
    else:
        saved = configure(admin)
    with restore_release():
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0008"):
            migrate(("accounts", "0007_supervise_cytology"))
        applied = MigrationExecutor(connection).loader.applied_migrations
        assert ("cytology", "0008_rescreen") in applied
        assert ("accounts", "0008_rescreen_gynecologic_cytology") in applied
        assert can_rescreen(admin) and type(saved).objects.get(pk=saved.pk) == saved
