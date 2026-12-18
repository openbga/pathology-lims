"""Direct inserts must retain selection, authority, chronology and exact audit evidence."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from core.models import AuditEvent
from core.signoffs import name_of
from cytology import rescreen as service
from cytology.models import (
    GynecologyScreen,
    RescreenDecision,
    RescreenDraw,
    RescreenEnrollment,
    RescreenMark,
    RescreenPolicy,
    RescreenResult,
)
from cytology.permissions import can_record_workload, can_rescreen, can_review, can_screen
from cytology.workload_selectors import day_for, limits_for, missing_days, rolling_summary
from histology.tests.conftest import he as he
from reports.tests.gynecology_helpers import supervise

from .primary_helpers import choices, screen
from .rescreen_helpers import authorize, configure, decide, draw, rescreen
from .test_primary import marked as marked
from .test_primary import offered as offered
from .test_primary_storage import fields
from .test_rescreen import independent as independent
from .test_rescreen import mark
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, state, today

pytestmark = pytest.mark.django_db


def raw(model, user, values, *, audit=None):
    pk = 100000
    values = {"recorded_by": user, "recorder": name_of(user)} | values
    if model == RescreenDraw:
        after = {"group": values["group_id"]}
    elif model == RescreenPolicy:
        after = {"sequence": values["sequence"], "previous": values.get("previous_id")}
    else:
        after = {
            "case": values["case_id"],
            "number": values.get("number", 1),
            "previous": values.get("previous_id"),
        }
    data = dict(
        actor=user,
        action=model._meta.label_lower,
        object_type=model._meta.label_lower,
        object_id=str(pk),
        after=after,
    )
    event = AuditEvent.objects.create(**(data | (audit or {})))
    return model.objects.create(pk=pk, audit_event=event, **values)


def refused(model, user, values, *, audit=None, rule="cytology_rescreen_valid"):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        raw(model, user, values, audit=audit)
    assert error.value.__cause__.diag.constraint_name == rule


def case_values(primary):
    return {
        "case_id": primary.case_id,
        "case_revision": primary.case_revision,
        "patient_id": primary.patient_id,
        "primary_id": primary.pk,
    }


def test_no_unaudited_primary_enrollment_or_policy_gap(admin, screener, marked, offered):
    initial = screen(screener, marked, *offered)
    with pytest.raises(IntegrityError) as error, transaction.atomic(), connection.cursor() as db:
        raw(RescreenPolicy, admin, {"percent": 10, "sequence": 1, "reason": "New policy."})
        db.execute("SET CONSTRAINTS cytology_rescreen_enrolled IMMEDIATE")
    assert error.value.__cause__.diag.constraint_name == "cytology_rescreen_enrolled"
    assert not RescreenPolicy.objects.exists() and GynecologyScreen.objects.get() == initial


def test_direct_negative_requires_enrollment_even_with_exact_primary_audit(
    admin, screener, marked, offered
):
    configure(admin)
    with pytest.raises(IntegrityError) as error, transaction.atomic(), connection.cursor() as db:
        row = GynecologyScreen.objects.create(**fields(screener, marked, offered))
        AuditEvent.objects.create(
            actor=screener,
            action="cytology.primary_screened",
            object_type=row._meta.label_lower,
            object_id=str(row.pk),
            after={"case": marked.pk, "number": 1, "previous": None},
        )
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert error.value.__cause__.diag.constraint_name == "cytology_rescreen_enrolled"
    assert not GynecologyScreen.objects.exists()


def test_draw_cannot_accept_supplied_members_or_rank_or_unauthorized_actor(
    admin, screener, marked, offered, independent, supervisor
):
    setting = configure(admin)
    first = screen(screener, marked, *offered)
    data = dict(group_id=first.pk, policy=setting, cause="manual")
    for change in (
        {"members": 1},
        {"quota": 0},
        {"ranking": [1]},
        {"algorithm": 2},
        {"winners": []},
        {"mandatory": [1]},
        {"replacements": [2]},
        {"group_id": first.pk + 1},
        {"cause": "expired"},
        {"cause": "full"},
        {"cause": "setup"},
        {"cause": "policy"},
    ):
        refused(RescreenDraw, independent, data | change, rule="cytology_rescreen_group")
    refused(RescreenDraw, supervisor, data, rule="cytology_rescreen_group")
    assert not RescreenDraw.objects.exists()
    assert draw(independent, marked).winners == [RescreenEnrollment.objects.get().pk]


def test_raw_result_checks_material_current_choices_grants_and_event(
    admin, screener, marked, offered, independent, supervisor, patient
):
    configure(admin)
    first = screen(screener, marked, *offered)
    values = case_values(first) | {"interpretation": offered[0], "action": "rescreen", "number": 1}
    refused(RescreenResult, independent, values)
    draw(independent, marked)
    refused(RescreenResult, supervisor, values, rule="cytology_rescreen_grant")
    refused(RescreenResult, authorize(screener), values)
    for change in (
        {"patient_id": patient.pk + 10},
        {"case_revision": 0},
        {"primary_id": first.pk + 1},
        {"interpretation": offered[1]},
        {"interpretation": None},
        {"action": "correct"},
        {"action": "void", "interpretation": None},
        {"action": "screen"},
        {"number": 2},
        {"previous_id": 10},
        {"reason": "  "},
    ):
        refused(RescreenResult, independent, values | change)
    refused(
        RescreenResult,
        independent,
        values | {"recorded_at": timezone.now() - timedelta(days=1)},
        rule="cytology_rescreen_time",
    )
    for audit in (
        {"before": {"case": marked.pk}},
        {"after": {}},
        {"object_type": "cytology.rescreenmark"},
        {"actor": admin},
        {"action": "other"},
        {"reason": "Private text."},
        {"object_id": "5"},
    ):
        refused(RescreenResult, independent, values, audit=audit, rule="cytology_rescreen_audited")
    refused(
        RescreenResult,
        independent,
        values | {"recorder": "Other"},
        rule="cytology_rescreen_audited",
    )
    assert not RescreenResult.objects.exists()
    raw(RescreenResult, independent, values)
    assert service.rescreen_state(marked.pk).stage == "clear"


def test_raw_marks_and_decisions_require_the_right_people_and_current_choices(
    admin, screener, marked, offered, independent, supervisor
):
    configure(admin)
    primary = screen(screener, marked, *offered)
    values = case_values(primary)
    refused(RescreenMark, admin, values | {"reason": "Other screener."})
    refused(RescreenMark, screener, values | {"reason": ""})
    refused(RescreenMark, screener, values | {"reason": "Marked.", "exhausted": True})
    marked_at = mark(screener, marked)
    assert marked_at.recorded_by == screener and marked_at.reason == "Example late entry."
    draw(screener, marked)
    result = rescreen(independent, marked, choices(supervisor, suffix="B")[0])
    decision = values | {
        "number": 1,
        "interpretation": offered[0],
        "result_id": result.pk,
        "reason": "Reviewed.",
    }
    refused(RescreenDecision, admin, decision, rule="cytology_rescreen_grant")
    supervise(supervisor)
    for change in (
        {"interpretation": choices(supervisor, suffix="C")[0]},
        {"result_id": result.pk + 1},
        {"number": 2},
        {"previous_id": 10},
        {"reason": "  "},
    ):
        refused(RescreenDecision, supervisor, decision | change)
    saved = decide(supervisor, marked)
    assert service.rescreen_state(marked.pk).decision_id == saved.pk
    for model in (
        RescreenPolicy,
        RescreenEnrollment,
        RescreenDraw,
        RescreenMark,
        RescreenResult,
        RescreenDecision,
    ):
        table = model._meta.db_table
        for statement in (f"UPDATE {table} SET recorder=recorder", f"DELETE FROM {table}"):
            with (
                pytest.raises(DatabaseError, match="Historical records"),
                transaction.atomic(),
                connection.cursor() as db,
            ):
                db.execute(statement)


def test_failed_audit_leaves_no_partial_setup_primary_or_review(
    admin, screener, marked, offered, independent, monkeypatch
):
    original = service.record_event

    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError("Interrupted transaction.")

    configure(admin)
    with monkeypatch.context() as patch:
        patch.setattr(service, "record_event", fail)
        with pytest.raises(RuntimeError):
            screen(screener, marked, *offered)
    assert not GynecologyScreen.objects.exists() and not RescreenEnrollment.objects.exists()
    assert not AuditEvent.objects.filter(action="cytology.primary_screened").exists()
    screen(screener, marked, *offered)
    draw(independent, marked)
    monkeypatch.setattr(service, "record_event", fail)
    with pytest.raises(RuntimeError):
        rescreen(independent, marked)
    assert not RescreenResult.objects.exists()
    assert not AuditEvent.objects.filter(action="cytology.rescreenresult").exists()
    assert state(independent)["slide_count"] == 0
    assert service.rescreen_state(marked.pk).stage == "waiting"


def test_group_grant_enables_workload_but_never_primary_or_draft(
    admin, screener, marked, offered, independent, supervisor
):
    screen(screener, marked, *offered)
    configure(admin)
    supervise(supervisor)
    grant = independent.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=independent, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not can_rescreen(independent) and not can_record_workload(independent)
    with pytest.raises(PermissionDenied):
        declare(independent)
    assert independent.pk not in {entry.user_id for entry in limits_for(supervisor, today()).rows}
    independent.groups.get().permissions.add(grant)
    assert can_record_workload(independent) and can_rescreen(independent)
    assert not can_screen(independent) and not can_review(independent)
    assert independent.pk in {entry.user_id for entry in limits_for(supervisor, today()).rows}
    policy(admin, 2)
    with pytest.raises(ValidationError) as error:
        rescreen(independent, marked)
    assert error.value.code == "workload_unassessed"
    assess(supervisor, independent, 2)
    with pytest.raises(ValidationError) as error:
        rescreen(independent, marked)
    assert error.value.code == "workload_hours"
    declare(independent)
    result = rescreen(independent, marked)
    now = timezone.now()
    reading = day_for(independent, independent.pk, today(), now)
    roll, _ = rolling_summary(independent, now)
    assert not missing_days(independent, now)
    assert reading.state == roll and roll.slide_count == 2 and roll.remaining == 0
    (event,) = reading.events
    assert (event.route, event.screening_id, event.slide_count) == ("rescreen", result.pk, 2)
    rescreen(independent, marked, action="void")
    with pytest.raises(ValidationError) as error:
        rescreen(independent, marked)
    assert error.value.code == "workload_exceeded"
    assert state(independent)["slide_count"] == 2
    assert not service.rescreen_state(marked.pk).route
