"""Start call log printing off for existing laboratories and new profiles."""

from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0014 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_lab WHERE call_log_placement <> 'off' OR call_log_revision <> 1)
        OR EXISTS (SELECT FROM core_auditevent WHERE action = 'lab.call_log_placement_changed')
    THEN
        RAISE EXCEPTION 'Refusing to unapply core.0014 while call log placement history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0013_amendment_signed"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="call_log_placement",
            field=models.CharField(
                choices=[
                    ("off", "Do not print"),
                    ("after_diagnoses", "After diagnoses"),
                    ("before_signature", "Before signature"),
                ],
                db_default="off",
                default="off",
                max_length=16,
                verbose_name="Call log on reports",
            ),
        ),
        migrations.AddField(
            model_name="lab",
            name="call_log_revision",
            field=models.PositiveBigIntegerField(db_default=1, default=1),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("call_log_placement__in", ["off", "after_diagnoses", "before_signature"]),
                    ("call_log_revision__gte", 1),
                ),
                name="lab_call_log_placement_valid",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
