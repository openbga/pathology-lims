"""Fix the route at accession, leaving all previously accessioned cases on their existing path."""

import django.db.models.deletion
from django.db import migrations, models

RULES = """
-- cases_case_number_matches (cases.0002) already holds this type FOR SHARE
-- until commit, including when the case was inserted outside the service.
CREATE FUNCTION cytology_workflow_accession() RETURNS trigger AS $$
BEGIN
    INSERT INTO cytology_workflow (case_id)
        SELECT NEW.id FROM catalog_casetype
         WHERE id = NEW.case_type_id AND kind = 'nongyn_cytology';
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cytology_workflow_accession AFTER INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cytology_workflow_accession();

-- The case trigger is the only writer. A later insert would change the
-- workflow of an existing case, even one of the right kind.
CREATE FUNCTION cytology_workflow_only_at_accession() RETURNS trigger AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'Only accessioning a case can set its cytology workflow.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cytology_workflow_only_at_accession BEFORE INSERT ON cytology_workflow
    FOR EACH ROW EXECUTE FUNCTION cytology_workflow_only_at_accession();
CREATE TRIGGER cytology_workflow_immutable BEFORE UPDATE OR DELETE ON cytology_workflow
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Like cases_type_keeps_prefix, inspect cases from a fresh reading after
-- waiting for any accession using this type. Include cases before cutover.
CREATE FUNCTION cytology_workflow_keep_kind() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF EXISTS (SELECT 1 FROM cases_case WHERE case_type_id = OLD.id) THEN
        RAISE EXCEPTION 'A used case type cannot switch to or from non-gynecologic cytology.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cytology_workflow_keep_kind BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN ((NEW.kind = 'nongyn_cytology') IS DISTINCT FROM (OLD.kind = 'nongyn_cytology'))
    EXECUTE FUNCTION cytology_workflow_keep_kind();
"""

REVERSE = """
DROP TRIGGER cytology_workflow_keep_kind ON catalog_casetype;
DROP FUNCTION cytology_workflow_keep_kind();
DROP TRIGGER cytology_workflow_immutable ON cytology_workflow;
DROP TRIGGER cytology_workflow_only_at_accession ON cytology_workflow;
DROP FUNCTION cytology_workflow_only_at_accession();
DROP TRIGGER cytology_workflow_accession ON cases_case;
DROP FUNCTION cytology_workflow_accession();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE catalog_casetype, cases_case, cytology_workflow IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying cytology.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM cytology_workflow) THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0001 while cases use the cytology workflow.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0006_marker_catalog"),
        ("histology", "0007_slide_period_indexes"),
    ]

    operations = [
        migrations.CreateModel(
            name="Workflow",
            fields=[
                (
                    "case",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="cytology_workflow",
                        serialize=False,
                        to="cases.case",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.RunSQL(RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
