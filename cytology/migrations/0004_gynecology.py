"""Route new gynecologic cases, including custom types, at accession only."""

import django.db.models.deletion
from django.db import migrations, models

RULES = """
-- cases_case_number_matches already holds the case type FOR SHARE.
CREATE FUNCTION cytology_gynecology_accession() RETURNS trigger AS $$
BEGIN
    INSERT INTO cytology_gynecologyworkflow (case_id)
        SELECT NEW.id FROM catalog_casetype
        WHERE id = NEW.case_type_id AND kind = 'gyn_cytology';
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cytology_gynecology_accession AFTER INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cytology_gynecology_accession();

CREATE TRIGGER cytology_gynecology_at_accession BEFORE INSERT ON cytology_gynecologyworkflow
    FOR EACH ROW EXECUTE FUNCTION cytology_workflow_only_at_accession();
CREATE TRIGGER cytology_gynecology_immutable BEFORE UPDATE OR DELETE ON cytology_gynecologyworkflow
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Check for any use, including earlier accessions, after any lock wait.
CREATE FUNCTION cytology_gynecology_keep_kind() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF EXISTS (SELECT FROM cases_case WHERE case_type_id = OLD.id) THEN
        RAISE EXCEPTION 'A used case type cannot switch to or from gynecologic cytology.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cytology_gynecology_keep_kind BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN ((NEW.kind = 'gyn_cytology') IS DISTINCT FROM (OLD.kind = 'gyn_cytology'))
    EXECUTE FUNCTION cytology_gynecology_keep_kind();
"""

REVERSE = """
DROP TRIGGER cytology_gynecology_keep_kind ON catalog_casetype;
DROP FUNCTION cytology_gynecology_keep_kind();
DROP TRIGGER cytology_gynecology_immutable ON cytology_gynecologyworkflow;
DROP TRIGGER cytology_gynecology_at_accession ON cytology_gynecologyworkflow;
DROP TRIGGER cytology_gynecology_accession ON cases_case;
DROP FUNCTION cytology_gynecology_accession();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE catalog_casetype, cases_case, cytology_gynecologyworkflow IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM cytology_gynecologyworkflow) THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0004 while gynecologic cases use this route.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("cytology", "0003_screening")]

    operations = [
        migrations.CreateModel(
            name="GynecologyWorkflow",
            fields=[
                (
                    "case",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="gynecology_workflow",
                        serialize=False,
                        to="cases.case",
                    ),
                ),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
