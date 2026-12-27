"""Keeping the retention rules and placing and releasing a case's retention hold."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from retention import services
from retention.models import RetentionHold, RetentionRule

pytestmark = pytest.mark.django_db

SOURCE = "Synthetic laboratory policy RP-1"


def new_rule(actor, **changes):
    values = dict(
        item_type="block",
        amount=10,
        unit="years",
        starts_from="receipt",
        source=SOURCE,
        reason="Policy adopted",
    )
    values.update(changes)
    return services.create_rule(actor=actor, **values)


def events(action):
    return list(AuditEvent.objects.filter(action=action).order_by("occurred_at", "id"))


def test_a_keeper_adds_and_changes_a_rule_with_attributed_audit_events(supervisor):
    rule = new_rule(supervisor, source="  " + SOURCE + "  ")
    assert (rule.amount, rule.unit, rule.source, rule.revision) == (10, "years", SOURCE, 1)
    [created] = events("retentionrule.created")
    assert created.actor == supervisor and created.reason == "Policy adopted"
    assert created.after["item_type"] == "block" and created.after["amount"] == 10
    changed = services.update_rule(
        actor=supervisor,
        rule_id=rule.pk,
        expected_revision=1,
        reason="State period is longer",
        amount=20,
        starts_from="collection",
    )
    assert (changed.amount, changed.starts_from, changed.revision) == (20, "collection", 2)
    [updated] = events("retentionrule.updated")
    assert updated.before["amount"] == 10 and updated.after["amount"] == 20
    assert updated.reason == "State period is longer"


def test_other_roles_and_client_accounts_are_refused(pathologist, histotechnologist, portal_user):
    for user in (pathologist, histotechnologist, portal_user):
        with pytest.raises(PermissionDenied):
            new_rule(user)
    assert not RetentionRule.objects.exists()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"item_type": "tissue"}, "item_type"),
        ({"amount": 0}, "amount"),
        ({"amount": 101}, "amount"),
        ({"amount": 1201, "unit": "months"}, "amount"),
        ({"amount": True}, "amount"),
        ({"amount": "10"}, "amount"),
        ({"unit": "weeks"}, "unit"),
        ({"starts_from": "examination"}, "starts_from"),
        ({"source": "   "}, "source"),
        ({"source": "x" * 301}, "source"),
        ({"source": "A\x00B"}, "source"),
    ],
)
def test_invalid_rules_are_refused_with_the_field_named(supervisor, changes, field):
    with pytest.raises(ValidationError) as error:
        new_rule(supervisor, **changes)
    assert field in error.value.message_dict
    assert not RetentionRule.objects.exists() and not events("retentionrule.created")


def test_a_change_needs_a_reason_the_current_revision_and_a_difference(supervisor):
    rule = new_rule(supervisor)
    update = dict(actor=supervisor, rule_id=rule.pk, expected_revision=1)
    with pytest.raises(ValidationError) as error:
        services.update_rule(**update, reason=" ", amount=12)
    assert "reason" in error.value.message_dict
    with pytest.raises(ValidationError, match="Change at least one detail"):
        services.update_rule(**update, reason="Same", amount=10, unit="years")
    services.update_rule(**update, reason="Retire", is_active=False)
    with pytest.raises(ValidationError, match="This rule changed"):
        services.update_rule(**update, reason="Stale form", is_active=True)
    with pytest.raises(TypeError):
        services.update_rule(**{**update, "expected_revision": 2}, reason="x", item_type="report")
    rule.refresh_from_db()
    assert rule.revision == 2 and not rule.is_active and rule.item_type == "block"


def test_the_database_keeps_rules_and_their_item_type(supervisor):
    rule = new_rule(supervisor)
    with pytest.raises(IntegrityError, match="keeps its item type"), transaction.atomic():
        RetentionRule.objects.filter(pk=rule.pk).update(item_type="report")
    with pytest.raises(IntegrityError, match="never deleted"), transaction.atomic():
        RetentionRule.objects.filter(pk=rule.pk).delete()
    assert RetentionRule.objects.get(pk=rule.pk).item_type == "block"


def test_a_rule_can_cover_clinical_specimens_and_no_item_type_outside_the_list(supervisor):
    rule = new_rule(supervisor, item_type="clinical_specimen", amount=7, unit="days")
    assert str(rule) == "Clinical specimens: 7 days from receipt in the laboratory"
    [created] = events("retentionrule.created")
    assert created.after["item_type"] == "clinical_specimen"
    with pytest.raises(IntegrityError, match="retentionrule_item_type"), transaction.atomic():
        RetentionRule.objects.create(
            item_type="specimen", amount=7, unit="days", starts_from="receipt", source="Policy"
        )


def test_the_item_type_is_unapplied_only_while_no_rule_covers_clinical_specimens(supervisor):
    """The schema of the release before clinical specimens, inside this test's transaction."""
    loader = MigrationExecutor(connection).loader
    earlier = loader.project_state(("retention", "0002_database_rules"))
    migration = loader.get_migration("retention", "0003_clinical_specimens")

    def move(way):
        with transaction.atomic(), connection.schema_editor(atomic=True) as editor:
            getattr(migration, way)(earlier.clone(), editor)

    new_rule(supervisor)
    move("unapply")
    with pytest.raises(IntegrityError, match="retentionrule_item_type"), transaction.atomic():
        new_rule(supervisor, item_type="clinical_specimen")
    move("apply")
    rule = new_rule(supervisor, item_type="clinical_specimen")
    services.update_rule(
        actor=supervisor, rule_id=rule.pk, expected_revision=1, reason="Retired", is_active=False
    )
    with pytest.raises(IntegrityError, match="retentionrule_item_type"):
        move("unapply")
    assert RetentionRule.objects.filter(item_type="clinical_specimen").count() == 1


def test_a_hold_is_placed_and_released_once_with_reasons(supervisor, case):
    hold = services.place_hold(actor=supervisor, case_id=case.pk, reason="  Litigation notice  ")
    assert hold.reason == "Litigation notice" and hold.is_open
    with pytest.raises(ValidationError, match="retention hold changed"):
        services.place_hold(actor=supervisor, case_id=case.pk, reason="Second")
    with pytest.raises(ValidationError, match="retention hold changed"):
        services.release_hold(
            actor=supervisor, case_id=case.pk, hold_id=hold.pk + 1, reason="Wrong hold"
        )
    released = services.release_hold(
        actor=supervisor, case_id=case.pk, hold_id=hold.pk, reason="Notice withdrawn"
    )
    assert not released.is_open and released.released_by == supervisor
    with pytest.raises(ValidationError, match="retention hold changed"):
        services.release_hold(actor=supervisor, case_id=case.pk, hold_id=hold.pk, reason="Again")
    [placed] = events("retentionhold.placed")
    [ended] = events("retentionhold.released")
    assert placed.reason == "Litigation notice" and placed.after["case"] == case.pk
    assert ended.reason == "Notice withdrawn" and ended.before["released_at"] is None
    assert ended.after["release_reason"] == "Notice withdrawn"
    again = services.place_hold(actor=supervisor, case_id=case.pk, reason="New notice")
    assert RetentionHold.objects.filter(case=case).count() == 2 and again.is_open


def test_holds_need_a_keeper_a_reason_and_a_case(supervisor, pathologist, case):
    with pytest.raises(PermissionDenied):
        services.place_hold(actor=pathologist, case_id=case.pk, reason="Not mine to place")
    for case_id in (0, -1, 2**63, "1", case.pk + 1000):
        with pytest.raises(ValidationError, match="Choose a case"):
            services.place_hold(actor=supervisor, case_id=case_id, reason="Missing case")
    with pytest.raises(ValidationError) as error:
        services.place_hold(actor=supervisor, case_id=case.pk, reason="  ")
    assert "reason" in error.value.message_dict
    with pytest.raises(ValidationError):
        services.place_hold(actor=supervisor, case_id=case.pk, reason="x" * 1001)
    hold = services.place_hold(actor=supervisor, case_id=case.pk, reason="Held")
    with pytest.raises(PermissionDenied):
        services.release_hold(actor=pathologist, case_id=case.pk, hold_id=hold.pk, reason="No")
    assert RetentionHold.objects.get().is_open


def test_the_database_keeps_a_hold_and_writes_its_release_once(supervisor, case):
    hold = services.place_hold(actor=supervisor, case_id=case.pk, reason="Held")
    with pytest.raises(IntegrityError, match="keeps its placement"), transaction.atomic():
        RetentionHold.objects.filter(pk=hold.pk).update(reason="Rewritten")
    with pytest.raises(IntegrityError, match="never deleted"), transaction.atomic():
        RetentionHold.objects.filter(pk=hold.pk).delete()
    services.release_hold(actor=supervisor, case_id=case.pk, hold_id=hold.pk, reason="Done")
    with pytest.raises(IntegrityError, match="keeps its placement"), transaction.atomic():
        RetentionHold.objects.filter(pk=hold.pk).update(release_reason="Rewritten")
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO retention_retentionhold (case_id, reason, placed_by_id, placed_at, "
            "release_reason) VALUES (%s, 'Two', %s, now(), ''), (%s, 'Open', %s, now(), '')",
            [case.pk, supervisor.pk, case.pk, supervisor.pk],
        )
