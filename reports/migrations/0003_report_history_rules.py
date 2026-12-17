"""The rules that place a report version in its case's history, keep the drafts it signed, and tie
it to its file, its report and its sign-off, whatever path writes the rows (0002 keeps each row as
written and consistent with its case, content and sign-off).

The case's history is ordered by sequences, never by times. Its diagnosis drafts' changes are
ordered by the case sequence of their revisions (signout.models.DiagnosisRevision.case_sequence,
signout 0005); a report version's place is its own sequence in the report (1 for the original,
issued under the case lock and checked by 0002: the next after the report's last version), after
the whole draft history, since no draft changes once the case has a version (below). Times only
must not go backwards, and a tie is accepted:

- A version is signed at or after the latest time of its case's history: its draft revisions'
  `saved_at` and the `signed_at` of its report's versions before it. It is never dated after the
  database's clock when it is written, unless it ties that latest time (a clock set back:
  reports.services then takes that time). Checked as it is written, under the case row's lock
  (FOR UPDATE, as a sign-out holds it), so a change of the case's drafts under way is committed or
  waits for it.
- A signed-out case's diagnosis drafts are kept as they were signed: a draft, a part link or a
  revision of a case that has a report version is refused, as it is written. The writer takes the
  case row FOR SHARE first, so it waits for a sign-out under way and then reads what it committed.
  signout.diagnosis refuses the same with a message (the case is past review).
- Checked once the whole transaction is written (DEFERRABLE INITIALLY DEFERRED constraint
  triggers; reports.services checks them before it returns): a report is written with its original
  version; a version with its PDF; and a sign-off that names a report version, or means Signed
  out, is the one that version was written with.

These rules decide from rows other transactions write, so they refuse at an isolation stricter than
READ COMMITTED (as the services do). Each refusal names its rule (the error's constraint name), so
a log names the rule without repeating the message. Workflow (who signs, and when) stays the
service's. Unapplying this migration while any report, version or file, or any audit event or
access record of one, is recorded is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE reports_report, reports_reportversion, reports_reportfile
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying reports.0003 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM reports_report)
             + (SELECT count(*) FROM reports_reportversion)
             + (SELECT count(*) FROM reports_reportfile);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'))
            + (SELECT count(*) FROM core_accessrecord WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply reports.0003: % reports, versions or files and % audit events '
            'or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION reports_require_read_committed(rule text) RETURNS void AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Report versions, and the diagnosis drafts of a case they keep, are '
            'written only at READ COMMITTED isolation: their rules decide from rows other '
            'transactions commit.'
            USING ERRCODE = 'check_violation', CONSTRAINT = rule;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- A version follows its case's history in time: at or after its latest time (a tie accepted), and
-- never after the database's clock unless it ties that time. Fires before 0002's
-- reports_reportversion_is_consistent (triggers of one event fire in name order).
CREATE FUNCTION reports_reportversion_follows_history() RETURNS trigger AS $$
DECLARE
    case_pk bigint;
    latest timestamptz;
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    SELECT case_id INTO case_pk FROM reports_report WHERE id = NEW.report_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- a version of no report: its foreign key refuses it
    END IF;
    -- The case row as a sign-out holds it: a draft change under way commits first (it holds the
    -- row FOR SHARE: reports_signed_out_keeps_drafts), and the reads below, new statements, see it.
    PERFORM 1 FROM cases_case WHERE id = case_pk FOR UPDATE;
    SELECT greatest(
        (SELECT max(saved_at) FROM signout_diagnosisrevision WHERE case_id = case_pk),
        (SELECT max(signed_at) FROM reports_reportversion WHERE report_id = NEW.report_id)
    ) INTO latest;
    IF NEW.signed_at < latest THEN
        RAISE EXCEPTION 'A report version is signed at or after the latest time of its case''s '
            'history (its diagnosis drafts'' revisions and its report''s versions before it): '
            'times never go backwards, and a tie is accepted.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.signed_at > greatest(statement_timestamp(), latest) THEN
        RAISE EXCEPTION 'A report version is signed at the database''s clock, or at the latest '
            'time of its case''s history where that clock reads earlier: never later.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_follows_history
    BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_follows_history();

-- 0002's reports_reportfile_is_consistent decides from the version and its sign-off: only at READ
-- COMMITTED (this fires first, by name).
CREATE FUNCTION reports_reportfile_checked_at_read_committed() RETURNS trigger AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportfile_checked_at_read_committed
    BEFORE INSERT ON reports_reportfile
    FOR EACH ROW EXECUTE FUNCTION reports_reportfile_checked_at_read_committed();

-- A signed-out case's drafts are kept as signed. On the draft, its part links and its revisions;
-- fires before signout's own triggers of the same event (name order), so this is said first.
CREATE FUNCTION reports_signed_out_keeps_drafts() RETURNS trigger AS $$
DECLARE
    case_ids bigint[];
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    IF TG_TABLE_NAME = 'signout_diagnosis' THEN
        case_ids := ARRAY[NEW.case_id];
        IF TG_OP = 'UPDATE' THEN
            case_ids := case_ids || OLD.case_id;
        END IF;
    ELSE
        case_ids := ARRAY(SELECT case_id FROM signout_diagnosis WHERE id = NEW.diagnosis_id);
        IF TG_OP = 'UPDATE' THEN
            case_ids := case_ids
                || ARRAY(SELECT case_id FROM signout_diagnosis WHERE id = OLD.diagnosis_id);
        END IF;
    END IF;
    -- A sign-out under way holds the case row FOR UPDATE until it commits: wait for it, then read
    -- what it committed (a new statement).
    PERFORM 1 FROM cases_case WHERE id = ANY(case_ids) ORDER BY id FOR SHARE;
    IF EXISTS (
        SELECT 1 FROM reports_reportversion AS v JOIN reports_report AS r ON r.id = v.report_id
        WHERE r.case_id = ANY(case_ids)
    ) THEN
        RAISE EXCEPTION 'A signed-out case''s diagnosis drafts are kept as they were signed: no '
            'draft, part link or revision of it is written once the case has a report version.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_signed_out_keeps_drafts
    BEFORE INSERT OR UPDATE ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_drafts();
CREATE TRIGGER reports_signed_out_keeps_drafts
    BEFORE INSERT OR UPDATE ON signout_diagnosispart
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_drafts();
CREATE TRIGGER reports_signed_out_keeps_drafts
    BEFORE INSERT ON signout_diagnosisrevision
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_drafts();

-- Checked once the transaction is written.
CREATE FUNCTION reports_report_has_its_original() RETURNS trigger AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    IF NOT EXISTS (
        SELECT 1 FROM reports_reportversion WHERE report_id = NEW.id AND sequence = 1
    ) THEN
        RAISE EXCEPTION 'A case''s report is written with its original version, in the same '
            'transaction.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER reports_report_has_its_original
    AFTER INSERT ON reports_report
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION reports_report_has_its_original();

CREATE FUNCTION reports_reportversion_has_its_file() RETURNS trigger AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    IF NOT EXISTS (SELECT 1 FROM reports_reportfile WHERE version_id = NEW.id) THEN
        RAISE EXCEPTION 'A report version is written with its PDF, in the same transaction.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER reports_reportversion_has_its_file
    AFTER INSERT ON reports_reportversion
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_has_its_file();

CREATE FUNCTION reports_signoff_signs_its_version() RETURNS trigger AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    IF NEW.record_type IS DISTINCT FROM 'reports.reportversion' OR NOT EXISTS (
        SELECT 1 FROM reports_reportversion WHERE id = NEW.record_id AND signoff_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'A sign-off of a report version, and every sign-off meaning Signed out, is '
            'the one a report version was written with, in the same transaction.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER reports_signoff_signs_its_version
    AFTER INSERT ON core_signoff
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (NEW.record_type = 'reports.reportversion' OR NEW.meaning = 'signed_out')
    EXECUTE FUNCTION reports_signoff_signs_its_version();
"""

DROP = """
DROP TRIGGER IF EXISTS reports_signoff_signs_its_version ON core_signoff;
DROP FUNCTION IF EXISTS reports_signoff_signs_its_version();
DROP TRIGGER IF EXISTS reports_reportversion_has_its_file ON reports_reportversion;
DROP FUNCTION IF EXISTS reports_reportversion_has_its_file();
DROP TRIGGER IF EXISTS reports_report_has_its_original ON reports_report;
DROP FUNCTION IF EXISTS reports_report_has_its_original();
DROP TRIGGER IF EXISTS reports_signed_out_keeps_drafts ON signout_diagnosisrevision;
DROP TRIGGER IF EXISTS reports_signed_out_keeps_drafts ON signout_diagnosispart;
DROP TRIGGER IF EXISTS reports_signed_out_keeps_drafts ON signout_diagnosis;
DROP FUNCTION IF EXISTS reports_signed_out_keeps_drafts();
DROP TRIGGER IF EXISTS reports_reportfile_checked_at_read_committed ON reports_reportfile;
DROP FUNCTION IF EXISTS reports_reportfile_checked_at_read_committed();
DROP TRIGGER IF EXISTS reports_reportversion_follows_history ON reports_reportversion;
DROP FUNCTION IF EXISTS reports_reportversion_follows_history();
DROP FUNCTION IF EXISTS reports_require_read_committed(text);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0002_report_database_rules"),
        ("signout", "0005_diagnosis_revision_rules"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
