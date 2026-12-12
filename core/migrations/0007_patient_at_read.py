from django.conf import settings
from django.db import migrations, models

# Rolling back a schema addition must never silently discard an attribution.
GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0007_patient_at_read requires READ COMMITTED isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_accessrecord IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_accessrecord WHERE patient_at_read_id IS NOT NULL) THEN
        RAISE EXCEPTION 'core.0007_patient_at_read stays applied: patient links have been recorded.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_signed_out_meaning"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="accessrecord",
            name="patient_at_read_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name="accessrecord",
            index=models.Index(
                condition=models.Q(("patient_at_read_id__isnull", False)),
                fields=["patient_at_read_id", "-occurred_at"],
                name="access_record_patient",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
