from django.db import migrations, models

# Unapplying drops the mark: refused while any access record carries one (the last operation, so
# it runs first when going down).
GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0005_access_record_emergency_use requires READ COMMITTED '
            'isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_accessrecord IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM core_accessrecord WHERE emergency_use_id IS NOT NULL) THEN
        RAISE EXCEPTION 'core.0005_access_record_emergency_use stays applied: access records '
            'are marked as emergency access. Run "manage.py migrate core" if a migration is left '
            'unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    """The access record's mark of emergency access (core.access.note's `emergency_use`): the use
    that let a staff account read, by id."""

    dependencies = [("core", "0004_lab_fixative_limit")]

    operations = [
        migrations.AddField(
            model_name="accessrecord",
            name="emergency_use_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name="accessrecord",
            index=models.Index(
                condition=models.Q(("emergency_use_id__isnull", False)),
                fields=["emergency_use_id", "occurred_at"],
                name="access_record_emergency",
            ),
        ),
        migrations.AddConstraint(
            model_name="accessrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("emergency_use_id__isnull", True), ("capacity", "laboratory"), _connector="OR"
                ),
                name="access_record_emergency_staff",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
