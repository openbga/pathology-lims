"""Mark an access record with the assistant connection a read was made through (core.access.
record_assistant_read): a staff read only, never one an emergency access use gave.

The check is added NOT VALID and then validated in its own statement (the migration is not atomic),
so the scan of existing reads, which all leave the new column empty, takes no lock that holds up
pages writing their reads. Unapplying is refused once a read was marked, so the append-only history
keeps which reads an assistant made."""

from django.db import migrations, models

CONDITION = models.Q(
    ("assistant_connection_id__isnull", True),
    models.Q(("capacity", "laboratory"), ("emergency_use_id__isnull", True)),
    _connector="OR",
)
GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM core_accessrecord WHERE assistant_connection_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Cannot remove the assistant mark after a read was made through one';
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("core", "0014_lab_call_log_placement")]

    operations = [
        migrations.AddField(
            model_name="accessrecord",
            name="assistant_connection_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddConstraint(
                    model_name="accessrecord",
                    constraint=models.CheckConstraint(
                        condition=CONDITION, name="access_record_assistant_staff"
                    ),
                ),
            ],
            database_operations=[
                migrations.RunSQL(
                    "ALTER TABLE core_accessrecord ADD CONSTRAINT access_record_assistant_staff "
                    "CHECK (assistant_connection_id IS NULL OR "
                    "(capacity = 'laboratory' AND emergency_use_id IS NULL)) NOT VALID",
                    "ALTER TABLE core_accessrecord DROP CONSTRAINT access_record_assistant_staff",
                ),
                migrations.RunSQL(
                    "ALTER TABLE core_accessrecord VALIDATE CONSTRAINT "
                    "access_record_assistant_staff",
                    migrations.RunSQL.noop,
                ),
            ],
        ),
        # Last, so that unapplying checks first.
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
