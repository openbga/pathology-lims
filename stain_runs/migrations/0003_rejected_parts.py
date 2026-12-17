"""Keep prior results and checks. Only future work must use material still accepted."""

from django.db import migrations

ACTIVE = """
CREATE OR REPLACE FUNCTION stain_runs_active_slide(key bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT 1 FROM histology_slide s
        JOIN cases_part p ON p.id = s.part_id
        LEFT JOIN histology_block b ON b.id = s.block_id
        WHERE s.id = key AND s.stain_revision_id IS NOT NULL
          AND s.checked_at IS NULL AND s.rejected_at IS NULL
          AND b.withdrawn_at IS NULL AND stain_runs_open_case(p.case_id)
          {part_rule}
    )
$$ LANGUAGE sql STABLE;
"""

GUARD = (
    ACTIVE.format(
        part_rule="AND NOT EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = p.id)"
    )
    + """
CREATE FUNCTION stain_runs_check_part() RETURNS trigger AS $$
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    IF EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = NEW.part_id) THEN
        RAISE EXCEPTION 'A slide from a rejected part cannot be checked.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_check_slide_part BEFORE UPDATE OF checked_at ON histology_slide
FOR EACH ROW WHEN (OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL)
EXECUTE FUNCTION stain_runs_check_part();
"""
)

# Keep the same reversal boundary as the checking gate this extends.
RESTORE = """
DO $$
BEGIN
    PERFORM stain_runs_require_read_committed('stain_runs_check_part');
    LOCK TABLE histology_slide, stain_runs_run IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM stain_runs_run) THEN
        RAISE EXCEPTION 'Stain run history must be retained.' USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER stain_runs_check_slide_part ON histology_slide;
DROP FUNCTION stain_runs_check_part();
""" + ACTIVE.format(part_rule="")


class Migration(migrations.Migration):
    dependencies = [
        ("requisitions", "0003_report_guard"),
        ("stain_runs", "0002_checking_gate"),
    ]
    operations = [migrations.RunSQL(GUARD, RESTORE)]
