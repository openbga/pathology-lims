"""The database rules of retention rules and holds.

A rule is retired, never deleted, and keeps its item type: a rule that covered another kind of item
would read, in its history, as the rule it replaced. A hold is never deleted; its placement never
changes, and its release is written once. retention.services refuses these changes earlier; the
database refuses them whatever path makes the change. reset_demo and the test runner's flush
empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION retention_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A % is kept, never deleted.', TG_ARGV[0]
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER retention_retentionrule_is_kept
    BEFORE DELETE ON retention_retentionrule
    FOR EACH ROW EXECUTE FUNCTION retention_record_is_kept('retention rule');
CREATE TRIGGER retention_retentionhold_is_kept
    BEFORE DELETE ON retention_retentionhold
    FOR EACH ROW EXECUTE FUNCTION retention_record_is_kept('retention hold');

CREATE FUNCTION retention_rule_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.item_type IS DISTINCT FROM OLD.item_type THEN
        RAISE EXCEPTION 'A retention rule keeps its item type: retire it and add another '
            'instead.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER retention_retentionrule_is_fixed
    BEFORE UPDATE OF id, item_type ON retention_retentionrule
    FOR EACH ROW EXECUTE FUNCTION retention_rule_is_fixed();

CREATE FUNCTION retention_hold_is_fixed() RETURNS trigger AS $$
BEGIN
    IF OLD.released_at IS NOT NULL
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.reason IS DISTINCT FROM OLD.reason
        OR NEW.placed_by_id IS DISTINCT FROM OLD.placed_by_id
        OR NEW.placed_at IS DISTINCT FROM OLD.placed_at THEN
        RAISE EXCEPTION 'A retention hold keeps its placement, and its release is written once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER retention_retentionhold_is_fixed
    BEFORE UPDATE ON retention_retentionhold
    FOR EACH ROW EXECUTE FUNCTION retention_hold_is_fixed();
"""
DROP = """
DROP TRIGGER IF EXISTS retention_retentionhold_is_fixed ON retention_retentionhold;
DROP FUNCTION IF EXISTS retention_hold_is_fixed();
DROP TRIGGER IF EXISTS retention_retentionrule_is_fixed ON retention_retentionrule;
DROP FUNCTION IF EXISTS retention_rule_is_fixed();
DROP TRIGGER IF EXISTS retention_retentionhold_is_kept ON retention_retentionhold;
DROP TRIGGER IF EXISTS retention_retentionrule_is_kept ON retention_retentionrule;
DROP FUNCTION IF EXISTS retention_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("retention", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, DROP)]
