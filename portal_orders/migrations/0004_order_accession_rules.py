"""The database rules of a case accessioned from a portal order: the case is of the organization that
submitted the order and is not cancelled, an order has at most one case that is not cancelled, and
a link is never changed or deleted. The insert locks the order, so two accessions of one order are
decided one after the other whatever path makes them. Unapplying is refused while a link exists.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE portal_orders_orderaccession IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM portal_orders_orderaccession) THEN
        RAISE EXCEPTION
            'Refusing to unapply portal_orders.0004: cases were accessioned from portal orders.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = """
CREATE FUNCTION portal_orders_accession_is_allowed() RETURNS trigger AS $$
BEGIN
    PERFORM FROM portal_orders_portalorder WHERE id = NEW.order_id FOR UPDATE;
    IF NOT EXISTS (
        SELECT FROM portal_orders_portalorder o JOIN cases_case c ON c.client_id = o.client_id
        WHERE o.id = NEW.order_id AND c.id = NEW.case_id AND c.cancelled_at IS NULL
    ) THEN
        RAISE EXCEPTION 'An order is accessioned as an open case of its own organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT FROM portal_orders_orderaccession a JOIN cases_case c ON c.id = a.case_id
        WHERE a.order_id = NEW.order_id AND c.cancelled_at IS NULL
    ) THEN
        RAISE EXCEPTION 'This order already has a case.' USING ERRCODE = 'unique_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_accession_is_allowed
    BEFORE INSERT ON portal_orders_orderaccession
    FOR EACH ROW EXECUTE FUNCTION portal_orders_accession_is_allowed();

CREATE FUNCTION portal_orders_accession_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'The link between an order and its case is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_accession_is_kept
    BEFORE UPDATE OR DELETE ON portal_orders_orderaccession
    FOR EACH ROW EXECUTE FUNCTION portal_orders_accession_is_kept();
"""
DROP = """
DROP TRIGGER IF EXISTS portal_orders_accession_is_kept ON portal_orders_orderaccession;
DROP FUNCTION IF EXISTS portal_orders_accession_is_kept();
DROP TRIGGER IF EXISTS portal_orders_accession_is_allowed ON portal_orders_orderaccession;
DROP FUNCTION IF EXISTS portal_orders_accession_is_allowed();
"""


class Migration(migrations.Migration):
    dependencies = [("portal_orders", "0003_order_accession")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
