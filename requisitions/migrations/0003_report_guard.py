"""A report and its requisition agree at the case lock.

These checks only apply to new writes. Existing versions keep the content they signed.
A nonholding administrative issue or recorded oral request remains open for follow-up.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION requisitions_open_case() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM 1 FROM cases_case WHERE id = NEW.case_id AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM reports_report r JOIN reports_reportversion v ON v.report_id = r.id
        WHERE r.case_id = NEW.case_id
    ) THEN
        RAISE EXCEPTION 'New requisition records require an open case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER requisitions_open_case BEFORE INSERT ON requisitions_deficiency
    FOR EACH ROW EXECUTE FUNCTION requisitions_open_case();
CREATE TRIGGER requisitions_open_case BEFORE INSERT ON requisitions_oralrequest
    FOR EACH ROW EXECUTE FUNCTION requisitions_open_case();

CREATE FUNCTION requisitions_holds_resolved() RETURNS trigger AS $$
DECLARE
    subject bigint;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT case_id INTO subject FROM reports_report WHERE id = NEW.report_id;
    PERFORM 1 FROM cases_case WHERE id = subject FOR UPDATE;
    IF EXISTS (
        SELECT 1 FROM requisitions_deficiency i
        WHERE i.case_id = subject AND i.holding
          AND NOT EXISTS (SELECT 1 FROM requisitions_decision d WHERE d.deficiency_id = i.id)
    ) THEN
        RAISE EXCEPTION 'Resolve every requisition hold before signing a report.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER requisitions_holds_resolved BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION requisitions_holds_resolved();

CREATE FUNCTION requisitions_part_reviewable() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    -- A decision already holds this case FOR UPDATE. A draft link takes FOR SHARE
    -- as in reports_signed_out_keeps_drafts, so the writer arriving second waits.
    PERFORM 1 FROM cases_case WHERE id = (SELECT case_id FROM cases_part WHERE id = NEW.part_id)
        FOR SHARE;
    IF TG_TABLE_NAME = 'requisitions_rejectedpart' THEN
        IF EXISTS (SELECT 1 FROM signout_diagnosispart
                   WHERE part_id = NEW.part_id AND released_at IS NULL) THEN
            RAISE EXCEPTION 'Release any active diagnosis before rejecting a part.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSIF EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = NEW.part_id) THEN
        RAISE EXCEPTION 'A rejected part cannot carry an active diagnosis.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER requisitions_part_reviewable BEFORE INSERT ON requisitions_rejectedpart
    FOR EACH ROW EXECUTE FUNCTION requisitions_part_reviewable();
CREATE TRIGGER requisitions_part_reviewable BEFORE INSERT OR UPDATE ON signout_diagnosispart
    FOR EACH ROW WHEN (NEW.released_at IS NULL)
    EXECUTE FUNCTION requisitions_part_reviewable();
"""

DROP = """
DROP TRIGGER requisitions_part_reviewable ON signout_diagnosispart;
DROP TRIGGER requisitions_part_reviewable ON requisitions_rejectedpart;
DROP FUNCTION requisitions_part_reviewable();
DROP TRIGGER requisitions_holds_resolved ON reports_reportversion;
DROP FUNCTION requisitions_holds_resolved();
DROP TRIGGER requisitions_open_case ON requisitions_oralrequest;
DROP TRIGGER requisitions_open_case ON requisitions_deficiency;
DROP FUNCTION requisitions_open_case();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE requisitions_deficiency, requisitions_oralrequest IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying requisitions.0003 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM requisitions_deficiency)
        OR EXISTS (SELECT 1 FROM requisitions_oralrequest)
    THEN
        RAISE EXCEPTION 'Refusing to unapply requisitions.0003: intake history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("requisitions", "0002_history"),
        ("reports", "0003_report_history_rules"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
