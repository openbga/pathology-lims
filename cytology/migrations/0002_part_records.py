"""Keep part revisions and their evidence without modifying the accession or any earlier work."""

import django.db.models.deletion
import django.db.models.functions.comparison
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER cytology_part_immutable BEFORE UPDATE OR DELETE ON cytology_partrecord
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION cytology_part_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior cytology_partrecord;
    source_time timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    -- Take the recording key before the case, just as a move does. The
    -- common case check locks the case and rejects changes after closure,
    -- a wrong patient or part, and a part rejected at intake.
    PERFORM FROM patients_patient WHERE id = NEW.patient_id FOR KEY SHARE;
    PERFORM further_work_case(NEW.case_id, NEW.part_id, NEW.patient_id, false);
    SELECT p.created_at INTO source_time FROM cases_part p
    JOIN cases_case c ON c.id = p.case_id
    JOIN cytology_workflow w ON w.case_id = c.id
    WHERE c.id = NEW.case_id AND c.revision = NEW.case_revision
      AND p.id = NEW.part_id AND p.revision = NEW.part_revision
      AND normalize(p.site_text, NFKC) ~ '\S'
    FOR UPDATE OF p;
    IF NOT FOUND OR NOT reports_call_staff(
        NEW.recorded_by_id, NEW.recorder, ARRAY['cytotechnologist', 'admin']
    ) THEN
        RAISE EXCEPTION 'Review the cytology case, part, source and recorder.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT * INTO prior FROM cytology_partrecord WHERE part_id = NEW.part_id
        ORDER BY number DESC LIMIT 1;
    IF NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
        OR (prior.id IS NULL AND NEW.volume = '' AND NEW.adequacy = '')
        OR (prior.id IS NOT NULL AND NEW.reason = '')
        OR (NEW.volume, NEW.adequacy) IS NOT DISTINCT FROM (prior.volume, prior.adequacy) THEN
        RAISE EXCEPTION 'Record a change to the current part details with its reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    -- Verify the entered spelling before generation of the numeric value.
    IF (NEW.volume <> '' AND NEW.volume COLLATE "C" !~ '^[0-9]{1,12}(\.[0-9]{1,6})?$')
        OR length(NEW.adequacy) > 2000
        OR (NEW.adequacy <> '' AND normalize(NEW.adequacy, NFKC) !~ '\S')
        OR (NEW.reason <> '' AND normalize(NEW.reason, NFKC) !~ '\S') THEN
        RAISE EXCEPTION 'Check the volume, adequacy and reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.recorded_at <> statement_timestamp()
        OR NEW.recorded_at < greatest(source_time, prior.recorded_at,
            (SELECT max(recorded_at) FROM cases_casecorrection WHERE case_id = NEW.case_id)) THEN
        RAISE EXCEPTION 'The part record must follow its source and earlier revisions.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_part_time';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_part_valid BEFORE INSERT ON cytology_partrecord
    FOR EACH ROW EXECUTE FUNCTION cytology_part_valid();

-- A fresh event for the exact immutable entry, with no patient or source text.
CREATE FUNCTION cytology_part_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent a
        WHERE a.object_type = 'cytology.partrecord' AND a.object_id = NEW.id::text
          AND a.xmin = NEW.xmin AND a.actor_id = NEW.recorded_by_id AND a.reason = NEW.reason
          AND a.action = CASE WHEN NEW.number = 1 THEN 'cytology.part_recorded'
                              ELSE 'cytology.part_corrected' END
          AND a.before = '{}'::jsonb AND a.after::text = jsonb_build_object(
              'case', NEW.case_id, 'case_revision', NEW.case_revision,
              'part', NEW.part_id, 'part_revision', NEW.part_revision,
              'number', NEW.number, 'previous', NEW.previous_id,
              'volume', NEW.volume, 'adequacy', NEW.adequacy
          )::text
    ) THEN
        RAISE EXCEPTION 'Keep the part record and its attributed history together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER cytology_part_audited AFTER INSERT ON cytology_partrecord
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION cytology_part_audited();
"""

REVERSE = """
DROP TRIGGER cytology_part_audited ON cytology_partrecord;
DROP FUNCTION cytology_part_audited();
DROP TRIGGER cytology_part_valid ON cytology_partrecord;
DROP FUNCTION cytology_part_valid();
DROP TRIGGER cytology_part_immutable ON cytology_partrecord;
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_partrecord IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_partrecord)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'cytology.partrecord')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type = 'cytology.partrecord') THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0002 while part records or their history exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("cytology", "0001_initial"),
        ("patients", "0003_patient_merges"),
        ("further_work", "0002_history"),
        ("reports", "0017_referral_summaries"),
        ("requisitions", "0003_report_guard"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PartRecord",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("part_revision", models.PositiveIntegerField()),
                ("number", models.PositiveIntegerField()),
                ("volume", models.CharField(blank=True, max_length=19, verbose_name="Volume (mL)")),
                (
                    "volume_value",
                    models.GeneratedField(
                        db_persist=True,
                        expression=django.db.models.functions.comparison.Cast(
                            django.db.models.functions.comparison.NullIf(
                                "volume", models.Value("")
                            ),
                            models.DecimalField(decimal_places=6, max_digits=18),
                        ),
                        null=True,
                        output_field=models.DecimalField(decimal_places=6, max_digits=18),
                    ),
                ),
                (
                    "adequacy",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cytology_records",
                        to="cases.part",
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
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.partrecord",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(fields=("part", "number"), name="cytology_part_number")
                ],
            },
        ),
        migrations.RunSQL(RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
