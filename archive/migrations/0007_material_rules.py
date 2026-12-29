"""Later work never uses a block or slide that is lent or disposed of, and neither takes an item
that an order for further work still needs.

The services refuse these conflicts first (archive.guards, further_work.status.needed). These
triggers check new rows only: the upgrade changes no record and accepts the ones that already
conflict, which can still be returned, corrected, cancelled or voided. A loan or disposal takes its
items FOR UPDATE and later work takes them FOR SHARE, as the services do, so of two conflicting
changes the second sees the first. A direct writer gives up rather than wait in reverse order.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION archive_hold_material(blocks bigint[], slides bigint[], alone boolean)
RETURNS void AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF alone THEN
        PERFORM FROM histology_block WHERE id = ANY(blocks) ORDER BY id FOR UPDATE NOWAIT;
        PERFORM FROM histology_slide WHERE id = ANY(slides) ORDER BY id FOR UPDATE NOWAIT;
    ELSE
        PERFORM FROM histology_block WHERE id = ANY(blocks) ORDER BY id FOR SHARE NOWAIT;
        PERFORM FROM histology_slide WHERE id = ANY(slides) ORDER BY id FOR SHARE NOWAIT;
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION archive_lent(blocks bigint[], slides bigint[]) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM archive_loanitem WHERE returned_at IS NULL
          AND (block_id = ANY(blocks) OR slide_id = ANY(slides))
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION archive_disposed(blocks bigint[], slides bigint[]) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM archive_disposalitem i JOIN archive_disposal d ON d.id = i.disposal_id
        WHERE NOT i.released AND d.recorded_at IS NOT NULL
          AND (i.block_id = ANY(blocks) OR i.slide_id = ANY(slides))
    );
$$ LANGUAGE sql STABLE;

-- As further_work.status.needed: the block or slide an outstanding order names, and the block its
-- named slide was cut from. With unreported, also a completed order that waits for its addendum.
CREATE FUNCTION archive_needed(blocks bigint[], slides bigint[], unreported boolean)
RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM further_work_order o
        JOIN cases_case c ON c.id = o.case_id AND c.cancelled_at IS NULL
        LEFT JOIN LATERAL (
            SELECT id, kind FROM further_work_event WHERE order_id = o.id
            ORDER BY sequence DESC LIMIT 1
        ) e ON true
        WHERE o.id IN (
            SELECT id FROM further_work_order WHERE block_id = ANY(blocks)
            UNION ALL SELECT id FROM further_work_order WHERE slide_id = ANY(slides)
            UNION ALL SELECT n.id FROM histology_slide s
                JOIN further_work_order n ON n.slide_id = s.id WHERE s.block_id = ANY(blocks)
        )
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = o.part_id)
          AND (coalesce(e.kind, '') NOT IN ('cancelled', 'completed') OR (
              unreported AND e.kind = 'completed' AND o.target_id IS NOT NULL AND NOT EXISTS (
                  SELECT FROM reports_reportversion WHERE further_completion_id = e.id
              )
          ))
    );
$$ LANGUAGE sql STABLE;

-- A new order after sign-out, a new output of one, a completion withdrawn, a send-out and a
-- consultation return. Loans and disposals begin once a case is closed, so work before sign-out
-- keeps its own rules. Staining, checking and cancelling need no more of the source.
CREATE FUNCTION archive_check_work() RETURNS trigger AS $$
DECLARE
    request further_work_order;
    parent bigint;
    blocks bigint[];
    slides bigint[];
    refused boolean := false;
BEGIN
    IF TG_TABLE_NAME IN ('further_work_order', 'further_work_event') THEN
        IF TG_TABLE_NAME = 'further_work_order' THEN
            request := NEW;
        ELSE
            SELECT * INTO request FROM further_work_order WHERE id = NEW.order_id;
        END IF;
        IF request.target_id IS NULL THEN
            RETURN NULL;
        END IF;
        SELECT block_id INTO parent FROM histology_slide WHERE id = request.slide_id;
        blocks := ARRAY[request.block_id, parent];
        slides := ARRAY[request.slide_id];
    ELSIF TG_TABLE_NAME = 'referrals_dispatchline' THEN
        IF NEW.kind = 'block' THEN
            blocks := ARRAY[NEW.item_id];
        ELSE
            slides := ARRAY[NEW.item_id];
        END IF;
    ELSE
        SELECT ARRAY[block_id], ARRAY[slide_id] INTO blocks, slides
            FROM consultations_receiptline WHERE id = NEW.receipt_id;
    END IF;
    PERFORM archive_hold_material(blocks, slides, false);
    IF parent IS NOT NULL THEN
        refused := EXISTS (SELECT FROM referrals_outstanding WHERE kind = 'block' AND item_id = parent);
    ELSIF TG_TABLE_NAME = 'referrals_dispatchline' THEN
        PERFORM FROM referrals_dispatch d JOIN reports_report r ON r.case_id = d.case_id
            JOIN reports_reportversion v ON v.report_id = r.id WHERE d.id = NEW.dispatch_id;
        IF FOUND THEN
            refused := archive_needed(blocks, slides, false);
        END IF;
    END IF;
    IF refused OR archive_lent(blocks, slides) OR archive_disposed(blocks, slides) THEN
        RAISE EXCEPTION 'This block or slide is lent, disposed of, out or needed for other work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_work_order AFTER INSERT ON further_work_order
FOR EACH ROW WHEN (NEW.target_id IS NOT NULL) EXECUTE FUNCTION archive_check_work();
CREATE TRIGGER archive_work_step AFTER INSERT ON further_work_event
FOR EACH ROW WHEN (NEW.kind IN ('output', 'invalidated')) EXECUTE FUNCTION archive_check_work();
CREATE TRIGGER archive_work_dispatch AFTER INSERT ON referrals_dispatchline
FOR EACH ROW EXECUTE FUNCTION archive_check_work();
CREATE TRIGGER archive_work_return AFTER INSERT ON consultations_returnline
FOR EACH ROW EXECUTE FUNCTION archive_check_work();

-- An item sent on a loan, and the items of a disposal once it is recorded.
CREATE FUNCTION archive_check_release() RETURNS trigger AS $$
DECLARE
    lending boolean := TG_TABLE_NAME = 'archive_loanitem';
    blocks bigint[];
    slides bigint[];
BEGIN
    IF TG_TABLE_NAME = 'archive_disposal' THEN
        SELECT array_agg(block_id) FILTER (WHERE block_id IS NOT NULL),
               array_agg(slide_id) FILTER (WHERE slide_id IS NOT NULL) INTO blocks, slides
            FROM archive_disposalitem WHERE disposal_id = NEW.id;
    ELSE
        blocks := ARRAY[NEW.block_id];
        slides := ARRAY[NEW.slide_id];
    END IF;
    IF TG_TABLE_NAME = 'archive_disposalitem' THEN
        PERFORM FROM archive_disposal WHERE id = NEW.disposal_id AND recorded_at IS NOT NULL;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
    END IF;
    PERFORM archive_hold_material(blocks, slides, true);
    IF archive_needed(blocks, slides, NOT lending)
       OR (lending AND archive_disposed(blocks, slides))
       OR (NOT lending AND archive_lent(blocks, slides))
       OR EXISTS (
           SELECT FROM referrals_outstanding
           WHERE (kind = 'block' AND item_id = ANY(blocks)) OR (kind = 'slide' AND item_id = ANY(slides))
       ) OR EXISTS (
           SELECT FROM consultations_returned WHERE block_id = ANY(blocks) OR slide_id = ANY(slides)
       ) THEN
        RAISE EXCEPTION 'This block or slide is lent, disposed of, out or needed for other work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_release_loan AFTER INSERT ON archive_loanitem
FOR EACH ROW EXECUTE FUNCTION archive_check_release();
CREATE TRIGGER archive_release_disposal AFTER UPDATE OF recorded_at ON archive_disposal
FOR EACH ROW WHEN (OLD.recorded_at IS NULL AND NEW.recorded_at IS NOT NULL)
EXECUTE FUNCTION archive_check_release();
CREATE TRIGGER archive_release_item AFTER INSERT ON archive_disposalitem
FOR EACH ROW EXECUTE FUNCTION archive_check_release();
"""

DROP = """
DROP TRIGGER IF EXISTS archive_release_item ON archive_disposalitem;
DROP TRIGGER IF EXISTS archive_release_disposal ON archive_disposal;
DROP TRIGGER IF EXISTS archive_release_loan ON archive_loanitem;
DROP FUNCTION IF EXISTS archive_check_release();
DROP TRIGGER IF EXISTS archive_work_return ON consultations_returnline;
DROP TRIGGER IF EXISTS archive_work_dispatch ON referrals_dispatchline;
DROP TRIGGER IF EXISTS archive_work_step ON further_work_event;
DROP TRIGGER IF EXISTS archive_work_order ON further_work_order;
DROP FUNCTION IF EXISTS archive_check_work();
DROP FUNCTION IF EXISTS archive_needed(bigint[], bigint[], boolean);
DROP FUNCTION IF EXISTS archive_disposed(bigint[], bigint[]);
DROP FUNCTION IF EXISTS archive_lent(bigint[], bigint[]);
DROP FUNCTION IF EXISTS archive_hold_material(bigint[], bigint[], boolean);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("archive", "0006_disposal_rules"),
        ("consultations", "0004_returns"),
        ("further_work", "0003_panel_orders"),
        ("histology", "0010_received_material"),
        ("referrals", "0004_sources"),
        ("reports", "0016_join_marker_results_and_named_collection_times"),
        ("requisitions", "0004_receipt_confirmation"),
    ]

    operations = [migrations.RunSQL(CREATE, DROP)]
