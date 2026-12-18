"""Record, for each look-up an assistant makes, the number of rows returned and the classes of the
fields sent: never the input or the answer. Unapplying is refused once a look-up has been recorded,
so the append-only history keeps what it said."""

import django.contrib.postgres.fields
from django.db import migrations, models

REVERSE = """
LOCK TABLE assistants_activity IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM assistants_activity WHERE row_count IS NOT NULL OR classes <> '{}'
    ) THEN
        RAISE EXCEPTION 'Cannot remove the look-up records after a look-up was recorded';
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("assistants", "0002_protect_history")]

    operations = [
        migrations.AddField(
            model_name="activity",
            name="classes",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.CharField(max_length=80),
                blank=True,
                db_default=[],
                default=list,
                size=None,
            ),
        ),
        migrations.AddField(
            model_name="activity",
            name="row_count",
            field=models.PositiveSmallIntegerField(null=True),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE),
    ]
