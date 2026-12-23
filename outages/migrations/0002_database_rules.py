"""The database rules of outage receipts. A receipt keeps its list and who entered it, and is never
deleted. A kept change is never changed or deleted. A closed list takes no receipt and no change of
one until it is opened again, and it closes only with every receipt matched or resolved and as many
on it as were counted on paper. A receipt's change locks its outage FOR SHARE, so it waits for a
closing and then sees it. Unapplying is refused while a receipt exists. reset_demo and the test
runner's flush empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE outages_paperreceipt IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM outages_paperreceipt) THEN
        RAISE EXCEPTION 'Refusing to unapply outages.0002: paper receipts are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = """
CREATE FUNCTION outages_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'An outage record is never deleted, and its kept changes never change.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outages_outage_is_kept
    BEFORE DELETE ON outages_outage
    FOR EACH ROW EXECUTE FUNCTION outages_record_is_kept();
CREATE TRIGGER outages_receipt_is_kept
    BEFORE DELETE ON outages_paperreceipt
    FOR EACH ROW EXECUTE FUNCTION outages_record_is_kept();
CREATE TRIGGER outages_change_is_kept
    BEFORE UPDATE OR DELETE ON outages_paperreceiptchange
    FOR EACH ROW EXECUTE FUNCTION outages_record_is_kept();

CREATE FUNCTION outages_receipt_is_allowed() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND (
        NEW.id IS DISTINCT FROM OLD.id
        OR NEW.outage_id IS DISTINCT FROM OLD.outage_id
        OR NEW.entered_by_id IS DISTINCT FROM OLD.entered_by_id
        OR NEW.entered_at IS DISTINCT FROM OLD.entered_at) THEN
        RAISE EXCEPTION 'A paper receipt keeps its list and who entered it.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM outages_outage WHERE id = NEW.outage_id AND closed_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'A closed list takes no change.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outages_receipt_is_allowed
    BEFORE INSERT OR UPDATE ON outages_paperreceipt
    FOR EACH ROW EXECUTE FUNCTION outages_receipt_is_allowed();

CREATE FUNCTION outages_outage_is_allowed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.opened_by_id IS DISTINCT FROM OLD.opened_by_id
        OR NEW.opened_at IS DISTINCT FROM OLD.opened_at
        OR (OLD.closed_at IS NOT NULL AND NEW.closed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'An outage keeps who opened it, and a closed list takes no change.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.closed_at IS NOT NULL AND (
        EXISTS (SELECT FROM outages_paperreceipt
                WHERE outage_id = NEW.id AND outcome = 'unmatched')
        OR NEW.paper_total IS DISTINCT FROM (
            SELECT count(*) FROM outages_paperreceipt
            WHERE outage_id = NEW.id AND outcome <> 'not_on_log')) THEN
        RAISE EXCEPTION 'A list closes with every receipt resolved and the paper log''s total.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outages_outage_is_allowed
    BEFORE UPDATE ON outages_outage
    FOR EACH ROW EXECUTE FUNCTION outages_outage_is_allowed();
"""
DROP = """
DROP TRIGGER IF EXISTS outages_outage_is_allowed ON outages_outage;
DROP FUNCTION IF EXISTS outages_outage_is_allowed();
DROP TRIGGER IF EXISTS outages_receipt_is_allowed ON outages_paperreceipt;
DROP FUNCTION IF EXISTS outages_receipt_is_allowed();
DROP TRIGGER IF EXISTS outages_change_is_kept ON outages_paperreceiptchange;
DROP TRIGGER IF EXISTS outages_receipt_is_kept ON outages_paperreceipt;
DROP TRIGGER IF EXISTS outages_outage_is_kept ON outages_outage;
DROP FUNCTION IF EXISTS outages_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("outages", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
