"""The database rules of closing a portal order: an order has at most one closing in force, none
while it has a case that is not cancelled, and takes no case while it is closed. Its replacement is
an order of the same organization that is not closed itself when it is named. A closing and its
reopening are never changed or deleted. Each insert locks the orders it names, in id order, so
closing, reopening and accessioning one order are decided one after the other whatever path makes
them. Unapplying is refused while a closing exists.
"""

from importlib import import_module

from django.db import migrations

ACCESSION = "FUNCTION portal_orders_accession_is_allowed()"
EARLIER = import_module("portal_orders.migrations.0004_order_accession_rules").CREATE
BODY = EARLIER.split(f"CREATE {ACCESSION}")[1].split("CREATE TRIGGER")[0]
LOCKED = "    PERFORM FROM portal_orders_portalorder WHERE id = NEW.order_id FOR UPDATE;\n"
CLOSED = """    IF EXISTS (
        SELECT FROM portal_orders_orderclosing c
        LEFT JOIN portal_orders_orderreopening r ON r.closing_id = c.id
        WHERE c.order_id = NEW.order_id AND r.id IS NULL
    ) THEN
        RAISE EXCEPTION 'A closed order is reopened before it is accessioned.'
            USING ERRCODE = 'check_violation';
    END IF;
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE portal_orders_orderclosing IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM portal_orders_orderclosing) THEN
        RAISE EXCEPTION 'Refusing to unapply portal_orders.0006: closed portal orders are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = (
    f"CREATE OR REPLACE {ACCESSION}"
    + BODY.replace(LOCKED, LOCKED + CLOSED)
    + """
CREATE FUNCTION portal_orders_closing_is_allowed() RETURNS trigger AS $$
BEGIN
    PERFORM FROM portal_orders_portalorder
        WHERE id IN (NEW.order_id, NEW.replacement_id) ORDER BY id FOR UPDATE;
    IF EXISTS (
        SELECT FROM portal_orders_orderclosing c
        LEFT JOIN portal_orders_orderreopening r ON r.closing_id = c.id
        WHERE c.order_id = NEW.order_id AND r.id IS NULL
    ) THEN
        RAISE EXCEPTION 'This order is already closed.' USING ERRCODE = 'unique_violation';
    END IF;
    IF EXISTS (
        SELECT FROM portal_orders_orderaccession a JOIN cases_case c ON c.id = a.case_id
        WHERE a.order_id = NEW.order_id AND c.cancelled_at IS NULL
    ) THEN
        RAISE EXCEPTION 'An order with a case that is not cancelled is not closed.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.replacement_id IS NOT NULL AND (
        NEW.replacement_id = NEW.order_id
        OR NOT EXISTS (
            SELECT FROM portal_orders_portalorder o
            JOIN portal_orders_portalorder other ON other.client_id = o.client_id
            WHERE o.id = NEW.order_id AND other.id = NEW.replacement_id
        )
        OR EXISTS (
            SELECT FROM portal_orders_orderclosing c
            LEFT JOIN portal_orders_orderreopening r ON r.closing_id = c.id
            WHERE c.order_id = NEW.replacement_id AND r.id IS NULL
        )
    ) THEN
        RAISE EXCEPTION 'An order is replaced by another order of its organization that is not closed.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_closing_is_allowed
    BEFORE INSERT ON portal_orders_orderclosing
    FOR EACH ROW EXECUTE FUNCTION portal_orders_closing_is_allowed();

CREATE FUNCTION portal_orders_reopening_holds_order() RETURNS trigger AS $$
BEGIN
    PERFORM FROM portal_orders_portalorder
        WHERE id = (SELECT order_id FROM portal_orders_orderclosing WHERE id = NEW.closing_id)
        FOR UPDATE;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_reopening_holds_order
    BEFORE INSERT ON portal_orders_orderreopening
    FOR EACH ROW EXECUTE FUNCTION portal_orders_reopening_holds_order();

CREATE FUNCTION portal_orders_closing_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'The closing or reopening of an order is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_closing_is_kept
    BEFORE UPDATE OR DELETE ON portal_orders_orderclosing
    FOR EACH ROW EXECUTE FUNCTION portal_orders_closing_is_kept();
CREATE TRIGGER portal_orders_reopening_is_kept
    BEFORE UPDATE OR DELETE ON portal_orders_orderreopening
    FOR EACH ROW EXECUTE FUNCTION portal_orders_closing_is_kept();
"""
)
DROP = f"""
DROP TRIGGER portal_orders_reopening_is_kept ON portal_orders_orderreopening;
DROP TRIGGER portal_orders_closing_is_kept ON portal_orders_orderclosing;
DROP FUNCTION portal_orders_closing_is_kept();
DROP TRIGGER portal_orders_reopening_holds_order ON portal_orders_orderreopening;
DROP FUNCTION portal_orders_reopening_holds_order();
DROP TRIGGER portal_orders_closing_is_allowed ON portal_orders_orderclosing;
DROP FUNCTION portal_orders_closing_is_allowed();
CREATE OR REPLACE {ACCESSION}{BODY}"""


class Migration(migrations.Migration):
    dependencies = [("portal_orders", "0005_order_closing")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
