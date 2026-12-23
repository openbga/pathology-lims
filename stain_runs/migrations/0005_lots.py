import django.db.models.deletion
import django.db.models.functions.datetime
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER stain_runs_lot_kept BEFORE UPDATE OR DELETE ON stain_runs_lot
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- The run lock orders a lot against the end of the run and against other lots of the run.
CREATE FUNCTION stain_runs_check_lot() RETURNS trigger AS $$
DECLARE
    earlier stain_runs_lot%ROWTYPE;
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    PERFORM id FROM stain_runs_run WHERE id = NEW.run_id FOR UPDATE;
    IF NOT FOUND OR NEW.recorded_at <> statement_timestamp() THEN
        RAISE EXCEPTION 'Record a lot on an existing run at the current time.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reason !~ '\S' AND EXISTS (SELECT 1 FROM stain_runs_result WHERE run_id = NEW.run_id) THEN
        RAISE EXCEPTION 'A lot recorded after the run ended needs a reason.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT * INTO earlier FROM stain_runs_lot WHERE id = NEW.replaces_id;
        IF earlier.run_id IS DISTINCT FROM NEW.run_id OR earlier.removed OR (NEW.removed AND
           (NEW.name, NEW.manufacturer, NEW.lot_number, NEW.expires_on) IS DISTINCT FROM
           (earlier.name, earlier.manufacturer, earlier.lot_number, earlier.expires_on)) THEN
            RAISE EXCEPTION 'A correction or removal replaces a current lot of the same run.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NOT NEW.removed AND EXISTS (
        SELECT 1 FROM stain_runs_lot l
        WHERE l.run_id = NEW.run_id AND NOT l.removed AND l.id IS DISTINCT FROM NEW.replaces_id
          AND upper(l.name) = upper(NEW.name) AND upper(l.lot_number) = upper(NEW.lot_number)
          AND NOT EXISTS (SELECT 1 FROM stain_runs_lot n WHERE n.replaces_id = l.id)
    ) THEN
        RAISE EXCEPTION 'A run lists each material and lot number once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_lot_check BEFORE INSERT ON stain_runs_lot
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_lot();
"""

DROP = """
DO $$
BEGIN
    LOCK TABLE stain_runs_lot IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM stain_runs_lot)
       OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type = 'stain_runs.lot')
    THEN
        RAISE EXCEPTION 'Lots recorded on stain runs must be retained.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER stain_runs_lot_check ON stain_runs_lot;
DROP FUNCTION stain_runs_check_lot();
DROP TRIGGER stain_runs_lot_kept ON stain_runs_lot;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("stain_runs", "0004_material_guards"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Lot",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("removed", models.BooleanField(default=False)),
                ("name", models.CharField(max_length=120)),
                ("manufacturer", models.CharField(max_length=120)),
                ("lot_number", models.CharField(max_length=80)),
                ("expires_on", models.DateField()),
                ("reason", models.CharField(blank=True, max_length=1000)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "replaces",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replacement",
                        to="stain_runs.lot",
                    ),
                ),
                (
                    "run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lots",
                        to="stain_runs.run",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "indexes": [
                    models.Index(
                        django.db.models.functions.text.Upper("lot_number"),
                        django.db.models.functions.text.Upper("name"),
                        name="stain_run_lot_trace",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("lot_number__regex", "\\S"),
                            ("manufacturer__regex", "\\S"),
                            ("name__regex", "\\S"),
                        ),
                        name="stain_run_lot_named",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("removed", False), ("replaces__isnull", True)),
                            models.Q(("reason__regex", "\\S"), ("replaces__isnull", False)),
                            _connector="OR",
                        ),
                        name="stain_run_lot_change_reason",
                    ),
                ],
            },
        ),
        migrations.RunSQL(RULES, DROP),
    ]
