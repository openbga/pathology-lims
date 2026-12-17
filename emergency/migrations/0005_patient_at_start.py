from django.db import migrations, models

# Rolling back a schema addition must never silently discard an attribution.
GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying emergency.0005_patient_at_start requires READ COMMITTED isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE emergency_emergencyuse IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM emergency_emergencyuse WHERE patient_at_start_id IS NOT NULL) THEN
        RAISE EXCEPTION 'emergency.0005_patient_at_start stays applied: patient links have been recorded.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("emergency", "0004_end_for_merge"),
    ]

    operations = [
        migrations.AddField(
            model_name="emergencyuse",
            name="patient_at_start_id",
            field=models.BigIntegerField(blank=True, db_index=True, null=True),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
