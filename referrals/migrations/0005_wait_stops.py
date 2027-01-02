import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER referrals_waitstop_kept BEFORE UPDATE OR DELETE ON referrals_waitstop
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Only the withdrawal of the latest original can have its wait stopped, on a case that is not
-- cancelled. Receiving an original locks the same case first, so the two take turns. The role is
-- the one that withdraws an original, without the patient permission: nothing is shown.
CREATE FUNCTION referrals_waitstop_step() RETURNS trigger AS $$
DECLARE
    decision referrals_sourcewithdrawal;
    original referrals_source;
    subject bigint;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO decision FROM referrals_sourcewithdrawal WHERE id = NEW.withdrawal_id;
    SELECT * INTO original FROM referrals_source WHERE id = decision.source_id;
    SELECT case_id INTO subject FROM referrals_dispatch WHERE id = original.dispatch_id;
    PERFORM FROM cases_case WHERE id = subject AND patient_id = NEW.patient_id
        AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review the active case.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM referrals_dispatch WHERE id = original.dispatch_id FOR UPDATE;
    IF EXISTS (SELECT FROM referrals_source later
               WHERE later.dispatch_id = original.dispatch_id
                 AND later.sequence > original.sequence)
       OR EXISTS (SELECT FROM referrals_dispatchrevision
                  WHERE dispatch_id = original.dispatch_id AND action IN ('cancelled', 'voided'))
       OR NEW.recorded_at <> statement_timestamp() OR NEW.recorded_at < decision.recorded_at
       OR NOT EXISTS (
            SELECT FROM accounts_user u
            JOIN accounts_user_groups m ON m.user_id = u.id
            JOIN auth_group g ON g.id = m.group_id
            WHERE u.id = NEW.actor_id AND u.client_id IS NULL AND u.is_active
              AND g.name IN ('supervisor', 'admin'))
    THEN
        RAISE EXCEPTION 'Check the latest original, its withdrawal and staff authority.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_waitstop_step BEFORE INSERT ON referrals_waitstop
FOR EACH ROW EXECUTE FUNCTION referrals_waitstop_step();

CREATE FUNCTION referrals_waitstop_complete() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent a
        JOIN referrals_sourcewithdrawal w ON w.id = NEW.withdrawal_id
        JOIN referrals_source s ON s.id = w.source_id
        JOIN referrals_dispatch d ON d.id = s.dispatch_id
        WHERE a.object_type = 'referrals.waitstop' AND a.object_id = NEW.id::text
          AND a.actor_id = NEW.actor_id AND a.action = 'referrals.wait_stopped'
          AND a.xmin = NEW.xmin AND a.before = '{}'::jsonb AND a.reason = ''
          AND a.after = jsonb_build_object('case', d.case_id, 'dispatch', d.id,
                                          'source', s.id, 'sequence', s.sequence)
    ) THEN
        RAISE EXCEPTION 'Record the stopped wait and its audit event together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_waitstop_complete AFTER INSERT ON referrals_waitstop
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_waitstop_complete();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE referrals_waitstop IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM referrals_waitstop)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'referrals.waitstop')
    THEN
        RAISE EXCEPTION 'Stopped waits must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER referrals_waitstop_complete ON referrals_waitstop;
DROP FUNCTION referrals_waitstop_complete();
DROP TRIGGER referrals_waitstop_step ON referrals_waitstop;
DROP FUNCTION referrals_waitstop_step();
DROP TRIGGER referrals_waitstop_kept ON referrals_waitstop;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("patients", "0003_patient_merges"),
        ("referrals", "0004_sources"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WaitStop",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("reason", models.CharField(max_length=1000)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "withdrawal",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="wait_stop",
                        to="referrals.sourcewithdrawal",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")),
                        name="referrals_wait_stop_reason",
                    )
                ],
            },
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
