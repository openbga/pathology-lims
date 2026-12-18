"""Keep the complete requisition history, including each part's preparation."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER cytology_gynecology_history_immutable
    BEFORE UPDATE OR DELETE ON cytology_gynecologyhistory
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION cytology_gynecology_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior cytology_gynecologyhistory;
    receipt timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    -- Follow the same lock order as a patient move. Every slide and rejection
    -- also serializes on this case, including when issued outside the service.
    PERFORM FROM patients_patient WHERE id = NEW.patient_id FOR KEY SHARE;
    SELECT c.created_at INTO receipt FROM cases_case c
    JOIN cytology_gynecologyworkflow w ON w.case_id = c.id
    WHERE c.id = NEW.case_id AND c.revision = NEW.case_revision AND c.patient_id = NEW.patient_id
    FOR UPDATE OF c;
    IF NOT FOUND OR NOT stain_runs_open_case(NEW.case_id)
       OR NOT reports_call_staff(
           NEW.recorded_by_id, NEW.recorder, ARRAY['client_services', 'supervisor', 'admin']
       ) THEN
        RAISE EXCEPTION 'Review the gynecologic case and recorder.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM FROM cases_part WHERE case_id = NEW.case_id ORDER BY sequence FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'The case requires at least one part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT * INTO prior FROM cytology_gynecologyhistory WHERE case_id = NEW.case_id
        ORDER BY number DESC LIMIT 1;
    IF NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
       OR (prior.id IS NULL) <> (NEW.reason = '')
       OR (NEW.last_menstrual_period, NEW.prior_abnormal_reports, NEW.treatment, NEW.biopsy,
           NEW.adjunct_tests, NEW.other_history, NEW.preparations) IS NOT DISTINCT FROM
          (prior.last_menstrual_period, prior.prior_abnormal_reports, prior.treatment, prior.biopsy,
           prior.adjunct_tests, prior.other_history, prior.preparations) THEN
        RAISE EXCEPTION 'Record a change to the current history with its reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < greatest(receipt, prior.recorded_at,
           (SELECT max(created_at) FROM cases_part WHERE case_id = NEW.case_id),
           (SELECT max(recorded_at) FROM cases_casecorrection WHERE case_id = NEW.case_id)) THEN
        RAISE EXCEPTION 'The history must follow receipt and prior revisions.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_gynecology_time';
    END IF;

    IF jsonb_typeof(NEW.other_history) <> 'array' OR jsonb_typeof(NEW.preparations) <> 'object'
       OR EXISTS (
           SELECT FROM unnest(ARRAY[NEW.last_menstrual_period, NEW.prior_abnormal_reports,
               NEW.treatment, NEW.biopsy, NEW.adjunct_tests, NEW.reason]) AS answer
           WHERE length(answer) > 2000 OR (answer <> '' AND normalize(answer, NFKC) !~ '\S')
       ) THEN
        RAISE EXCEPTION 'Check the history, preparations and reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF jsonb_array_length(NEW.other_history) > 50 OR EXISTS (
        SELECT FROM jsonb_array_elements(NEW.other_history) AS item
        WHERE jsonb_typeof(item->'label') IS DISTINCT FROM 'string'
           OR jsonb_typeof(item->'value') IS DISTINCT FROM 'string'
           OR item <> jsonb_build_object('label', item->'label', 'value', item->'value')
           OR length(item->>'label') > 120 OR normalize(item->>'label', NFKC) !~ '\S'
           OR length(item->>'value') > 2000
           OR (item->>'value' <> '' AND normalize(item->>'value', NFKC) !~ '\S')
    ) THEN
        RAISE EXCEPTION 'Check the additional history fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    -- Each active part has one method. A rejected part keeps its earlier
    -- method, if any. Even rejected slides fix the original preparation.
    IF EXISTS (
        SELECT FROM jsonb_each_text(NEW.preparations) m
        WHERE m.value IS NULL OR m.value NOT IN ('smear', 'liquid_based')
           OR NOT EXISTS (SELECT FROM cases_part p WHERE p.case_id = NEW.case_id AND p.id::text = m.key)
    ) OR EXISTS (
        SELECT FROM cases_part p LEFT JOIN requisitions_rejectedpart r ON r.part_id = p.id
        WHERE p.case_id = NEW.case_id AND (
            (r.part_id IS NULL AND (NOT (NEW.preparations ? p.id::text)
                OR normalize(p.site_text, NFKC) !~ '\S'))
            OR ((r.part_id IS NOT NULL OR EXISTS (SELECT FROM histology_slide s WHERE s.part_id = p.id))
                AND NEW.preparations->p.id::text IS DISTINCT FROM prior.preparations->p.id::text)
        )
    ) THEN
        RAISE EXCEPTION 'Check the preparations for the current parts and slides.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_gynecology_valid BEFORE INSERT ON cytology_gynecologyhistory
    FOR EACH ROW EXECUTE FUNCTION cytology_gynecology_valid();

CREATE FUNCTION cytology_gynecology_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent a
        WHERE a.object_type = 'cytology.gynecologyhistory' AND a.object_id = NEW.id::text
          AND a.xmin = NEW.xmin AND a.actor_id = NEW.recorded_by_id AND a.reason = NEW.reason
          AND a.action = CASE WHEN NEW.number = 1 THEN 'cytology.gynecology_recorded'
                              ELSE 'cytology.gynecology_corrected' END
          AND a.before = '{}'::jsonb AND a.after::text = jsonb_build_object(
              'case', NEW.case_id, 'case_revision', NEW.case_revision,
              'number', NEW.number, 'previous', NEW.previous_id,
              'last_menstrual_period', NEW.last_menstrual_period,
              'prior_abnormal_reports', NEW.prior_abnormal_reports,
              'treatment', NEW.treatment, 'biopsy', NEW.biopsy, 'adjunct_tests', NEW.adjunct_tests,
              'other_history', NEW.other_history, 'preparations', NEW.preparations
          )::text
    ) THEN
        RAISE EXCEPTION 'Keep the gynecologic record and its attributed history together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER cytology_gynecology_audited AFTER INSERT ON cytology_gynecologyhistory
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION cytology_gynecology_audited();
"""

REVERSE = """
DROP TRIGGER cytology_gynecology_audited ON cytology_gynecologyhistory;
DROP FUNCTION cytology_gynecology_audited();
DROP TRIGGER cytology_gynecology_valid ON cytology_gynecologyhistory;
DROP FUNCTION cytology_gynecology_valid();
DROP TRIGGER cytology_gynecology_history_immutable ON cytology_gynecologyhistory;
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_gynecologyhistory IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_gynecologyhistory)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'cytology.gynecologyhistory')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type = 'cytology.gynecologyhistory') THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0005 while gynecologic history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("cytology", "0004_gynecology"),
        ("patients", "0003_patient_merges"),
        ("reports", "0018_cytology_review"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GynecologyHistory",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("number", models.PositiveIntegerField()),
                (
                    "last_menstrual_period",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "prior_abnormal_reports",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "treatment",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "biopsy",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "adjunct_tests",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "other_history",
                    models.JSONField(
                        blank=True,
                        default=list,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                    ),
                ),
                ("preparations", models.JSONField()),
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
                        to="cytology.gynecologyhistory",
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
                    models.UniqueConstraint(
                        fields=("case", "number"), name="cytology_gynecology_number"
                    )
                ],
            },
        ),
        migrations.RunSQL(RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
