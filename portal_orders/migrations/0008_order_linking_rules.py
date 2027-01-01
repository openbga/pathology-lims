"""The database rules of linking an order to a case accessioned without it: a case has at most one
order, and an order at most one case that is not cancelled, leaving removed links out. Each insert
locks the order, then the case, so linking, accessioning and closing one order, linking one case and
cancelling or correcting it are decided one after the other whatever path makes them. Only a link
made afterwards is removed, and only while its case is not cancelled. A removal is never changed or
deleted. Unapplying is refused while a case was linked afterwards.
"""

from importlib import import_module

from django.db import migrations

CLOSING_RULES = import_module("portal_orders.migrations.0006_order_closing_rules")
ACCESSION = CLOSING_RULES.ACCESSION
CLOSING = "FUNCTION portal_orders_closing_is_allowed()"
EARLIER_ACCESSION = CLOSING_RULES.BODY.replace(
    CLOSING_RULES.LOCKED, CLOSING_RULES.LOCKED + CLOSING_RULES.CLOSED
)
EARLIER_CLOSING = CLOSING_RULES.CREATE.split(f"CREATE {CLOSING}")[1].split("CREATE TRIGGER")[0]

# The case an order already has, in both functions: a removed link no longer counts.
TAKEN = "WHERE a.order_id = NEW.order_id AND c.cancelled_at IS NULL"
KEPT = (
    TAKEN
    + """
            AND NOT EXISTS (SELECT FROM portal_orders_orderunlinking u WHERE u.link_id = a.id)"""
)
HAS_ORDER = """    PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
    IF EXISTS (
        SELECT FROM portal_orders_orderaccession a
        WHERE a.case_id = NEW.case_id
            AND NOT EXISTS (SELECT FROM portal_orders_orderunlinking u WHERE u.link_id = a.id)
    ) THEN
        RAISE EXCEPTION 'This case already has an order.' USING ERRCODE = 'unique_violation';
    END IF;
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE portal_orders_orderaccession, portal_orders_orderunlinking
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM portal_orders_orderaccession WHERE reason <> '') THEN
        RAISE EXCEPTION
            'Refusing to unapply portal_orders.0008: cases were linked to portal orders afterwards.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = (
    f"CREATE OR REPLACE {ACCESSION}"
    + EARLIER_ACCESSION.replace(CLOSING_RULES.CLOSED, CLOSING_RULES.CLOSED + HAS_ORDER).replace(
        TAKEN, KEPT
    )
    + f"CREATE OR REPLACE {CLOSING}"
    + EARLIER_CLOSING.replace(TAKEN, KEPT)
    + """
CREATE FUNCTION portal_orders_unlinking_is_allowed() RETURNS trigger AS $$
DECLARE
    link portal_orders_orderaccession%ROWTYPE;
BEGIN
    SELECT * INTO link FROM portal_orders_orderaccession WHERE id = NEW.link_id;
    PERFORM FROM portal_orders_portalorder WHERE id = link.order_id FOR UPDATE;
    PERFORM FROM cases_case WHERE id = link.case_id FOR UPDATE;
    IF link.reason = '' THEN
        RAISE EXCEPTION 'The link of a case accessioned from its order is not removed.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT FROM cases_case WHERE id = link.case_id AND cancelled_at IS NOT NULL) THEN
        RAISE EXCEPTION 'A cancelled case keeps its order.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER portal_orders_unlinking_is_allowed
    BEFORE INSERT ON portal_orders_orderunlinking
    FOR EACH ROW EXECUTE FUNCTION portal_orders_unlinking_is_allowed();
CREATE TRIGGER portal_orders_unlinking_is_kept
    BEFORE UPDATE OR DELETE ON portal_orders_orderunlinking
    FOR EACH ROW EXECUTE FUNCTION portal_orders_accession_is_kept();
"""
)
DROP = f"""
DROP TRIGGER portal_orders_unlinking_is_kept ON portal_orders_orderunlinking;
DROP TRIGGER portal_orders_unlinking_is_allowed ON portal_orders_orderunlinking;
DROP FUNCTION portal_orders_unlinking_is_allowed();
CREATE OR REPLACE {ACCESSION}{EARLIER_ACCESSION}
CREATE OR REPLACE {CLOSING}{EARLIER_CLOSING}"""


class Migration(migrations.Migration):
    dependencies = [("portal_orders", "0007_order_linking")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
