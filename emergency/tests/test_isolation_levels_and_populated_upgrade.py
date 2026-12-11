"""From the independent fix verification (EA-02, EA-06): the write services work at READ
COMMITTED and its PostgreSQL equivalent, read-only pages at the stricter levels, and the populated
predecessor of this batch (main at d61cd05) migrates forward, back and forward again with its
data. Synthetic data only."""

from io import StringIO

import pytest
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder

from accounts.acting import hold_actor
from accounts.roles import EMERGENCY_CAPABILITY
from emergency import access, selectors, services
from emergency.tests.conftest import shown


@pytest.fixture
def staff_authorities(user_with_emergency, reviewer, lab_settings, a_case):
    return user_with_emergency, reviewer, lab_settings, a_case


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["READ COMMITTED", "READ UNCOMMITTED"])
def test_supported_transaction_levels(staff_authorities, level):
    owner, reviewer, lab_settings, case = staff_authorities
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        use = services.start(
            actor=owner,
            case_id=case.pk,
            reason=lab_settings.reasons[0],
            explanation="Synthetic exercise.",
            settings_revision=lab_settings.revision,
        )
        assert access.locked_grant(hold_actor(owner), case.pk) == use
        ended = services.end(actor=owner, use_id=use.pk)
        review = services.record_review(
            actor=reviewer,
            use_id=use.pk,
            outcome="appropriate",
            note="Exercise reviewed.",
            shown=shown(use, reviewer),
        )
        assert use.started_at <= ended.ended_at <= review.reviewed_at


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_read_only_page_projections_remain_available(staff_authorities, make_use, level):
    owner, reviewer, _, case = staff_authorities
    use = make_use(owner, case)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level + " READ ONLY")
        assert (
            access.page_grant(
                owner,
                case.pk,
                viewer=False,
                roles=["histotechnologist"],
                capabilities=[EMERGENCY_CAPABILITY],
            )
            == use
        )
        assert selectors.uses().get(pk=use.pk).in_force
        assert selectors.awaiting_review_figure(reviewer)[0] == 1
        assert selectors.shown_to_reviewer(use) == ([], "in-force")


@pytest.mark.django_db(transaction=True)
def test_populated_predecessor_forward_reverse_and_reapply():
    assert connection.settings_dict["NAME"].startswith("test_")
    predecessors = [
        ("emergency", "zero"),
        ("core", "0004_lab_fixative_limit"),
        ("accounts", "0003_database_rules"),
    ]
    changed = {
        ("accounts", "0004_emergency_access_capability"),
        ("core", "0005_access_record_emergency_use"),
        ("emergency", "0001_initial"),
        ("emergency", "0002_database_rules"),
    }
    fixative = ("core", "0004_lab_fixative_limit")
    out = StringIO()

    def migrate(*targets):
        call_command("migrate", *targets, stdout=out, interactive=False)

    def before():
        for app, target in predecessors:
            migrate(app, target)
        applied = set(MigrationRecorder(connection).applied_migrations())
        assert fixative in applied and applied.isdisjoint(changed)

    def state():
        return (
            MigrationExecutor(connection)._create_project_state(with_applied_migrations=True).apps
        )

    def existing_data():
        apps = state()
        assert apps.get_model("core", "Lab").objects.get(pk=1).fixative_limit_hours == 36
        row = apps.get_model("core", "AccessRecord").objects.get(pk=record_id)
        assert row.account_id == account_id and row.request_ref == "qa-predecessor"
        return row

    try:
        before()
        apps = state()
        account_id = apps.get_model("accounts", "User").objects.create(username="qa-reader").pk
        apps.get_model("core", "Lab").objects.create(
            pk=1, name="Synthetic Laboratory", fixative_limit_hours=36
        )
        record_id = (
            apps.get_model("core", "AccessRecord")
            .objects.create(
                account_id=account_id,
                capacity="laboratory",
                kind="record",
                object_type="patients.patient",
                object_id="57",
                request_ref="qa-predecessor",
            )
            .pk
        )
        migrate()
        assert set(MigrationRecorder(connection).applied_migrations()) >= changed
        assert existing_data().emergency_use_id is None
        assert Permission.objects.filter(codename="use_emergency_access").exists()
        before()
        assert not hasattr(existing_data(), "emergency_use_id")
        assert not Permission.objects.filter(codename="use_emergency_access").exists()
    finally:
        migrate()
    assert existing_data().emergency_use_id is None
