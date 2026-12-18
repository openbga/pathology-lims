"""Keep newly routed gynecologic cases out of ordinary review and issue."""

from django.db import migrations

CREATE = """
-- Reports and drafts cannot change cases. Every version requires an existing
-- report and every draft revision requires an existing draft of the same case.
CREATE FUNCTION reports_gynecology_gate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM cases_case WHERE id = NEW.case_id)
       OR EXISTS (SELECT FROM cytology_gynecologyworkflow WHERE case_id = NEW.case_id) THEN
        RAISE EXCEPTION 'Ordinary review requires an accession outside the gynecologic workflow.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_gate BEFORE INSERT ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_gate();
CREATE TRIGGER reports_gynecology_gate BEFORE INSERT ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_gate();
CREATE TRIGGER reports_gynecology_gate BEFORE INSERT ON reports_report
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_gate();

-- A single statement can insert an accession and related rows before its
-- AFTER INSERT trigger fixes the route. Check the other direction as well.
CREATE FUNCTION reports_gynecology_accession() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM signout_diagnosis WHERE case_id = NEW.case_id)
       OR EXISTS (SELECT FROM histology_sendback WHERE case_id = NEW.case_id)
       OR EXISTS (SELECT FROM reports_report WHERE case_id = NEW.case_id) THEN
        RAISE EXCEPTION 'A gynecologic accession cannot include ordinary review.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_accession BEFORE INSERT ON cytology_gynecologyworkflow
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_accession();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_gynecologyworkflow IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM cytology_gynecologyworkflow) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0019 while gynecologic cases use this route.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER reports_gynecology_accession ON cytology_gynecologyworkflow;
DROP FUNCTION reports_gynecology_accession();
DROP TRIGGER reports_gynecology_gate ON reports_report;
DROP TRIGGER reports_gynecology_gate ON histology_sendback;
DROP TRIGGER reports_gynecology_gate ON signout_diagnosis;
DROP FUNCTION reports_gynecology_gate();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0018_cytology_review"),
        ("cytology", "0004_gynecology"),
    ]
    operations = [migrations.RunSQL(CREATE, REVERSE)]
