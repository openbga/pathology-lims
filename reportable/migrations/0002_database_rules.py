"""The database rules of the lists of reportable tumors and of their queue (reportable.models).

Nothing here is ever deleted. A rule changes only by being retired. A queue entry names a version of
its own case and starts waiting; what it is about stays as queued, and it matches rules of its own
list only. It moves from waiting to an
outcome or to a later report's place, and only an outcome is ever taken back. reportable's own code
never does otherwise; the database refuses it whatever path makes the change. reset_demo and the
test runner's flush empty the tables with TRUNCATE, which fires no trigger. Unapplying is refused
while a case is queued.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION reportable_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Reportable lists, rules and queue entries are kept, never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reportable_list_is_kept BEFORE DELETE ON reportable_reportablelist
    FOR EACH ROW EXECUTE FUNCTION reportable_record_is_kept();
CREATE TRIGGER reportable_rule_is_kept BEFORE DELETE ON reportable_reportablerule
    FOR EACH ROW EXECUTE FUNCTION reportable_record_is_kept();
CREATE TRIGGER reportable_entry_is_kept BEFORE DELETE ON reportable_queuedreport
    FOR EACH ROW EXECUTE FUNCTION reportable_record_is_kept();
CREATE TRIGGER reportable_match_is_kept BEFORE UPDATE OR DELETE ON reportable_queuedreport_rules
    FOR EACH ROW EXECUTE FUNCTION reportable_record_is_kept();

CREATE FUNCTION reportable_rule_only_retires() RETURNS trigger AS $$
BEGIN
    IF NOT OLD.is_active OR (to_jsonb(NEW) - 'is_active') IS DISTINCT FROM (to_jsonb(OLD) - 'is_active')
    THEN
        RAISE EXCEPTION 'A rule is retired and another added, never changed.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reportable_rule_only_retires BEFORE UPDATE ON reportable_reportablerule
    FOR EACH ROW EXECUTE FUNCTION reportable_rule_only_retires();

CREATE FUNCTION reportable_entry_starts_waiting() RETURNS trigger AS $$
BEGIN
    IF NEW.status <> 'waiting' OR NOT EXISTS (
        SELECT FROM reports_reportversion version
        JOIN reports_report report ON report.id = version.report_id
        WHERE version.id = NEW.version_id AND report.case_id = NEW.case_id)
    THEN
        RAISE EXCEPTION 'A queue entry starts waiting and names a report of its own case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reportable_entry_starts_waiting BEFORE INSERT ON reportable_queuedreport
    FOR EACH ROW EXECUTE FUNCTION reportable_entry_starts_waiting();

CREATE FUNCTION reportable_match_of_its_list() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM reportable_queuedreport entry
        JOIN reportable_reportablerule rule ON rule.list_id = entry.list_id
        WHERE entry.id = NEW.queuedreport_id AND rule.id = NEW.reportablerule_id)
    THEN
        RAISE EXCEPTION 'A queue entry matches rules of its own list.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reportable_match_of_its_list BEFORE INSERT ON reportable_queuedreport_rules
    FOR EACH ROW EXECUTE FUNCTION reportable_match_of_its_list();

CREATE FUNCTION reportable_entry_moves_on() RETURNS trigger AS $$
DECLARE
    outcome text[] := ARRAY['status', 'reported_on', 'method', 'reason', 'decided_at',
        'decided_by_id'];
BEGIN
    IF (to_jsonb(NEW) - outcome) IS DISTINCT FROM (to_jsonb(OLD) - outcome)
        OR (OLD.status = 'waiting') = (NEW.status = 'waiting')
        OR OLD.status = 'replaced'
    THEN
        RAISE EXCEPTION 'A queue entry stays as queued, and an outcome changes only by being taken back.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reportable_entry_moves_on BEFORE UPDATE ON reportable_queuedreport
    FOR EACH ROW EXECUTE FUNCTION reportable_entry_moves_on();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE reportable_queuedreport IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reportable_queuedreport) THEN
        RAISE EXCEPTION 'Refusing to unapply reportable.0002: cases are queued.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER reportable_entry_moves_on ON reportable_queuedreport;
DROP FUNCTION reportable_entry_moves_on();
DROP TRIGGER reportable_match_of_its_list ON reportable_queuedreport_rules;
DROP FUNCTION reportable_match_of_its_list();
DROP TRIGGER reportable_entry_starts_waiting ON reportable_queuedreport;
DROP FUNCTION reportable_entry_starts_waiting();
DROP TRIGGER reportable_rule_only_retires ON reportable_reportablerule;
DROP FUNCTION reportable_rule_only_retires();
DROP TRIGGER reportable_match_is_kept ON reportable_queuedreport_rules;
DROP TRIGGER reportable_entry_is_kept ON reportable_queuedreport;
DROP TRIGGER reportable_rule_is_kept ON reportable_reportablerule;
DROP TRIGGER reportable_list_is_kept ON reportable_reportablelist;
DROP FUNCTION reportable_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reportable", "0001_initial"),
        ("reports", "0027_section_codes"),
    ]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
