"""Keep new internal work and referral custody consistent in both directions."""

from django.db import migrations

CREATE = """
-- Dispatch and return hold the case FOR UPDATE before changing any line.
-- A direct writer may already hold a slide or run. As in stain_runs.0004 it
-- must give up rather than wait in reverse order. Check the typed keys in a
-- fresh statement after acquiring the case lock. Their ancestry is permanent.
CREATE FUNCTION referrals_require_internal(
    subject bigint, blocks bigint[], slides bigint[], rule text
) RETURNS void AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = subject FOR SHARE NOWAIT;
    IF NOT FOUND OR EXISTS (
        SELECT FROM referrals_outstanding
        WHERE (kind = 'block' AND item_id = ANY(blocks))
           OR (kind = 'slide' AND item_id = ANY(slides))
    ) THEN
        RAISE EXCEPTION 'Record the return before using an item out on a send-out.'
            USING ERRCODE = 'check_violation', CONSTRAINT = rule;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- An inventory is a count of the whole listed set. A child match needs
-- its confirmed source as well. Do not lock an item resolved by a mismatch.
CREATE FUNCTION referrals_check_match() RETURNS trigger AS $$
DECLARE
    blocks bigint[];
    slides bigint[];
BEGIN
    IF TG_TABLE_NAME = 'stations_inventory' THEN
        slides := NEW.slide_ids;
    ELSIF NEW.inventory_id IS NOT NULL THEN
        SELECT slide_ids INTO slides FROM stations_inventory WHERE id = NEW.inventory_id;
    ELSE
        IF NEW.source_kind = 'block' THEN
            blocks := ARRAY[NEW.source_id];
        END IF;
        IF NEW.scanned_kind = 'block' THEN
            blocks := ARRAY[NEW.scanned_id];
        ELSIF NEW.scanned_kind = 'slide' THEN
            slides := ARRAY[NEW.scanned_id];
        END IF;
    END IF;
    PERFORM referrals_require_internal(NEW.case_id, blocks, slides, TG_NAME);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_inventory AFTER INSERT ON stations_inventory
FOR EACH ROW EXECUTE FUNCTION referrals_check_match();
CREATE TRIGGER referrals_match AFTER INSERT ON stations_scan
FOR EACH ROW WHEN (NEW.outcome IN ('matched','already')) EXECUTE FUNCTION referrals_check_match();

-- The roster itself does not reserve an item. Check a new selection and
-- recheck each match and count, including a count linked to earlier evidence.
-- Sealing a ledger with uncounted rows is still possible.
CREATE FUNCTION referrals_check_run() RETURNS trigger AS $$
DECLARE
    subject bigint;
    blocks bigint[];
    slides bigint[];
BEGIN
    IF TG_TABLE_NAME IN ('processing_attempt','stain_runs_attempt') THEN
        IF NOT EXISTS (SELECT FROM stations_scan WHERE id = NEW.scan_id AND outcome = 'matched') THEN
            RETURN NULL;
        END IF;
    END IF;
    IF TG_TABLE_NAME IN ('processing_embedding','processing_expected') THEN
        subject := NEW.case_id;
        blocks := ARRAY[NEW.block_id];
    ELSIF TG_TABLE_NAME = 'stain_runs_expected' THEN
        subject := NEW.case_id;
        slides := ARRAY[NEW.slide_id];
    ELSIF TG_TABLE_NAME IN ('processing_attempt','processing_member') THEN
        SELECT case_id, ARRAY[block_id] INTO subject, blocks
            FROM processing_expected WHERE id = NEW.expected_id;
    ELSE
        SELECT case_id, ARRAY[slide_id] INTO subject, slides
            FROM stain_runs_expected WHERE id = NEW.expected_id;
    END IF;
    PERFORM referrals_require_internal(subject, blocks, slides, TG_NAME);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_embedding AFTER INSERT ON processing_embedding
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_processing_roster AFTER INSERT ON processing_expected
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_processing_attempt AFTER INSERT ON processing_attempt
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_processing_count AFTER INSERT ON processing_member
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_stain_roster AFTER INSERT ON stain_runs_expected
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_stain_attempt AFTER INSERT ON stain_runs_attempt
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();
CREATE TRIGGER referrals_stain_count AFTER INSERT ON stain_runs_member
FOR EACH ROW EXECUTE FUNCTION referrals_check_run();

-- Cutting and checking against a block require that block. Staining
-- and rejecting a slide do not.
-- Direct preparations have no block and remain independent of sibling items.
CREATE FUNCTION referrals_check_material() RETURNS trigger AS $$
DECLARE
    blocks bigint[];
    slides bigint[];
BEGIN
    IF TG_TABLE_NAME = 'histology_block' THEN
        blocks := ARRAY[NEW.id];
    ELSIF TG_OP = 'INSERT' THEN
        blocks := ARRAY[NEW.block_id];
    ELSE
        slides := ARRAY[NEW.id];
        IF OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL THEN
            blocks := ARRAY[NEW.block_id];
        END IF;
    END IF;
    PERFORM referrals_require_internal(
        (SELECT case_id FROM cases_part WHERE id = NEW.part_id), blocks, slides, TG_NAME
    );
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_withdrawal AFTER UPDATE OF withdrawn_at ON histology_block
FOR EACH ROW WHEN (OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NOT NULL)
EXECUTE FUNCTION referrals_check_material();
CREATE TRIGGER referrals_cut AFTER INSERT ON histology_slide
FOR EACH ROW WHEN (NEW.block_id IS NOT NULL) EXECUTE FUNCTION referrals_check_material();
CREATE TRIGGER referrals_slide AFTER UPDATE OF stained_at, checked_at, rejected_at ON histology_slide
FOR EACH ROW WHEN ((OLD.stained_at IS NULL AND NEW.stained_at IS NOT NULL)
                OR (OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL)
                OR (OLD.rejected_at IS NULL AND NEW.rejected_at IS NOT NULL))
EXECUTE FUNCTION referrals_check_material();

-- Rejection of a completed output and invalidation of a signed-case
-- completion reopen the request. Its source must be available again.
CREATE FUNCTION referrals_check_order() RETURNS trigger AS $$
DECLARE
    request further_work_order;
    output bigint;
BEGIN
    IF TG_TABLE_NAME = 'further_work_order' THEN
        request := NEW;
    ELSE
        SELECT * INTO request FROM further_work_order WHERE id = NEW.order_id;
        output := NEW.slide_id;
    END IF;
    PERFORM referrals_require_internal(
        request.case_id, ARRAY[request.block_id], ARRAY[request.slide_id, output], TG_NAME
    );
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_order AFTER INSERT ON further_work_order
FOR EACH ROW EXECUTE FUNCTION referrals_check_order();
CREATE TRIGGER referrals_order_step AFTER INSERT ON further_work_event
FOR EACH ROW WHEN (NEW.kind <> 'cancelled') EXECUTE FUNCTION referrals_check_order();

-- The case update or the requisition decision already owns its case.
-- Check the line too: in one transaction a cancellation could follow the
-- initial dispatch revision but precede the actual item.
CREATE FUNCTION referrals_check_closure() RETURNS trigger AS $$
DECLARE
    blocked boolean;
BEGIN
    PERFORM cases_require_read_committed();
    IF TG_TABLE_NAME = 'cases_case' THEN
        blocked := EXISTS (
            SELECT FROM referrals_outstanding l JOIN referrals_dispatch d ON d.id = l.dispatch_id
            WHERE d.case_id = NEW.id
        );
    ELSIF TG_TABLE_NAME = 'requisitions_rejectedpart' THEN
        blocked := EXISTS (SELECT FROM referrals_outstanding WHERE part_id = NEW.part_id);
    ELSE
        blocked := EXISTS (
            SELECT FROM referrals_dispatch d JOIN cases_case c ON c.id = d.case_id
            WHERE d.id = NEW.dispatch_id AND c.cancelled_at IS NOT NULL
        );
    END IF;
    IF blocked THEN
        RAISE EXCEPTION 'Keep the case and affected part open for a send-out return.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_case AFTER UPDATE OF cancelled_at ON cases_case
FOR EACH ROW WHEN (OLD.cancelled_at IS NULL AND NEW.cancelled_at IS NOT NULL)
EXECUTE FUNCTION referrals_check_closure();
CREATE TRIGGER referrals_part AFTER INSERT ON requisitions_rejectedpart
FOR EACH ROW EXECUTE FUNCTION referrals_check_closure();
CREATE TRIGGER referrals_active_case AFTER INSERT ON referrals_dispatchline
FOR EACH ROW EXECUTE FUNCTION referrals_check_closure();

-- 0002 pairs the first handling successor with the exact return or void.
-- Anchor on the immutable send, even before the pairing row is inserted.
-- An observation never replaces a handling head. A later ordinary transfer
-- starts its own history of corrections.
CREATE FUNCTION referrals_keep_resolution() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT FROM custody_custodyevent e JOIN referrals_dispatchline l ON l.sent_id = e.previous_id
        WHERE e.id = NEW.previous_id
    ) THEN
        RAISE EXCEPTION 'A recorded send-out return or void cannot be corrected.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_resolution AFTER INSERT ON custody_custodyevent
FOR EACH ROW WHEN (NEW.action = 'corrected') EXECUTE FUNCTION referrals_keep_resolution();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE referrals_dispatch, referrals_dispatchline, referrals_dispatchrevision,
        referrals_returnattempt IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM referrals_dispatch) OR EXISTS (SELECT FROM referrals_dispatchline)
       OR EXISTS (SELECT FROM referrals_dispatchrevision) OR EXISTS (SELECT FROM referrals_returnattempt)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type IN ('referrals.dispatchrevision',
                                                                   'referrals.returnattempt')) THEN
        RAISE EXCEPTION 'Send-out history must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER referrals_resolution ON custody_custodyevent;
DROP FUNCTION referrals_keep_resolution();
DROP TRIGGER referrals_active_case ON referrals_dispatchline;
DROP TRIGGER referrals_part ON requisitions_rejectedpart;
DROP TRIGGER referrals_case ON cases_case;
DROP FUNCTION referrals_check_closure();
DROP TRIGGER referrals_order_step ON further_work_event;
DROP TRIGGER referrals_order ON further_work_order;
DROP FUNCTION referrals_check_order();
DROP TRIGGER referrals_slide ON histology_slide;
DROP TRIGGER referrals_cut ON histology_slide;
DROP TRIGGER referrals_withdrawal ON histology_block;
DROP FUNCTION referrals_check_material();
DROP TRIGGER referrals_stain_count ON stain_runs_member;
DROP TRIGGER referrals_stain_attempt ON stain_runs_attempt;
DROP TRIGGER referrals_stain_roster ON stain_runs_expected;
DROP TRIGGER referrals_processing_count ON processing_member;
DROP TRIGGER referrals_processing_attempt ON processing_attempt;
DROP TRIGGER referrals_processing_roster ON processing_expected;
DROP TRIGGER referrals_embedding ON processing_embedding;
DROP FUNCTION referrals_check_run();
DROP TRIGGER referrals_match ON stations_scan;
DROP TRIGGER referrals_inventory ON stations_inventory;
DROP FUNCTION referrals_check_match();
DROP FUNCTION referrals_require_internal(bigint,bigint[],bigint[],text);
"""


class Migration(migrations.Migration):
    dependencies = [("referrals", "0002_dispatch")]

    operations = [migrations.RunSQL(CREATE, DROP)]
