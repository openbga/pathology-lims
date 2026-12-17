"""Apply after older checking writers drain. Never revisit existing checks or reports."""

from django.db import migrations

CREATE = """
CREATE FUNCTION stain_runs_check_slide() RETURNS trigger AS $$
DECLARE
    required boolean;
    decision text;
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    SELECT (data #>> '{stain,needs_control}')::boolean INTO required
      FROM catalog_stainrevision WHERE id = NEW.stain_revision_id;
    SELECT coalesce(r.outcome, '') INTO decision
      FROM stain_runs_member m JOIN stain_runs_expected e ON e.id = m.expected_id
      LEFT JOIN stain_runs_result r ON r.run_id = e.run_id
      WHERE m.slide_id = NEW.id AND r.outcome IS DISTINCT FROM 'abandoned'
      ORDER BY m.id DESC LIMIT 1;
    IF decision = '' OR (required AND decision IS DISTINCT FROM 'acceptable') THEN
        RAISE EXCEPTION 'This slide lacks a completed run with the required control result.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_check_slide BEFORE UPDATE OF checked_at ON histology_slide
FOR EACH ROW WHEN (OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL)
EXECUTE FUNCTION stain_runs_check_slide();
"""

DROP = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying stain runs requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE histology_slide, stain_runs_run IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM stain_runs_run) THEN
        RAISE EXCEPTION 'Stain run history must be retained.' USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER stain_runs_check_slide ON histology_slide;
DROP FUNCTION stain_runs_check_slide();
"""


class Migration(migrations.Migration):
    dependencies = [("stain_runs", "0001_initial")]
    operations = [migrations.RunSQL(CREATE, DROP)]
