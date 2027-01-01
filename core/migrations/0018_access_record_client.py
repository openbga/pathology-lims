"""Record the organization a portal account belonged to when it read something (core.access.note),
so that moving the account later does not change which organization opened a report.

The check is added NOT VALID and then validated in its own statement (the migration is not atomic),
so the scan of existing reads, which all leave the new column empty, takes no lock that holds up
pages writing their reads. Unapplying is refused once a read has one, so the append-only history
keeps it."""

from django.db import migrations, models

CONDITION = models.Q(
    ("client_at_read_id__isnull", True),
    ("capacity", "client"),
    _connector="OR",
)
GUARD = """
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM core_accessrecord WHERE client_at_read_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply core.0018: portal reads name their organization.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("core", "0017_lab_portal_order_limit")]

    operations = [
        migrations.AddField(
            model_name="accessrecord",
            name="client_at_read_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddConstraint(
                    model_name="accessrecord",
                    constraint=models.CheckConstraint(
                        condition=CONDITION, name="access_record_client_portal"
                    ),
                ),
            ],
            database_operations=[
                migrations.RunSQL(
                    "ALTER TABLE core_accessrecord ADD CONSTRAINT access_record_client_portal "
                    "CHECK (client_at_read_id IS NULL OR capacity = 'client') NOT VALID",
                    "ALTER TABLE core_accessrecord DROP CONSTRAINT access_record_client_portal",
                ),
                migrations.RunSQL(
                    "ALTER TABLE core_accessrecord VALIDATE CONSTRAINT access_record_client_portal",
                    migrations.RunSQL.noop,
                ),
            ],
        ),
        # Last, so that unapplying checks first.
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
