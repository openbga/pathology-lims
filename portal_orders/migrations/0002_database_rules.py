"""The database rules of portal orders: an order is the original request, never changed or deleted,
and the request number counter only grows. portal_orders.services writes an order once; the database
refuses anything else whatever path makes the change. Unapplying is refused while an order exists.
reset_demo and the test runner's flush empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE portal_orders_portalorder IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM portal_orders_portalorder) THEN
        RAISE EXCEPTION 'Refusing to unapply portal_orders.0002: portal orders are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = """
CREATE FUNCTION portal_orders_order_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A submitted order is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_order_is_kept
    BEFORE UPDATE OR DELETE ON portal_orders_portalorder
    FOR EACH ROW EXECUTE FUNCTION portal_orders_order_is_kept();

CREATE FUNCTION portal_orders_counter_only_grows() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A number counter is never deleted.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.key IS DISTINCT FROM OLD.key OR NEW.last < OLD.last THEN
        RAISE EXCEPTION 'A number counter only grows.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_counter_only_grows
    BEFORE UPDATE OR DELETE ON portal_orders_portalordercounter
    FOR EACH ROW EXECUTE FUNCTION portal_orders_counter_only_grows();
"""
DROP = """
DROP TRIGGER IF EXISTS portal_orders_counter_only_grows ON portal_orders_portalordercounter;
DROP FUNCTION IF EXISTS portal_orders_counter_only_grows();
DROP TRIGGER IF EXISTS portal_orders_order_is_kept ON portal_orders_portalorder;
DROP FUNCTION IF EXISTS portal_orders_order_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("portal_orders", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
