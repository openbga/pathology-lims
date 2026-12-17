"""Serialize new bench work with requisition decisions. Leave prior history intact."""

from django.db import migrations

CREATE = """
-- A rejecting decision holds its case FOR UPDATE through the deferred check of
-- its rejected parts. Services take the same case locks before material and runs.
-- A direct writer may already hold a slide or run, so never wait in reverse
-- order. Read rejection in a separate statement after taking the case locks.
CREATE FUNCTION requisitions_require_material(parts bigint[], rule text) RETURNS void AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM id FROM cases_case
        WHERE id IN (SELECT case_id FROM cases_part WHERE id = ANY(parts))
        ORDER BY id FOR SHARE NOWAIT;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = ANY(parts)) THEN
        RAISE EXCEPTION 'New work cannot use material from a rejected part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = rule;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- The existing ownership checks establish the permanent ancestry of each item.
-- Assembly verifies the whole inventory, including a sibling that became inactive.
-- Never take a lock on the other case resolved by an observation.
CREATE FUNCTION stations_check_material() RETURNS trigger AS $$
DECLARE
    kind text;
    item bigint;
    slides bigint[];
    parts bigint[];
BEGIN
    IF TG_TABLE_NAME = 'stations_inventory' THEN
        slides := NEW.slide_ids;
    ELSIF TG_TABLE_NAME = 'custody_custodyevent' THEN
        kind := NEW.kind;
        item := NEW.item_id;
    ELSIF NEW.inventory_id IS NOT NULL THEN
        SELECT slide_ids INTO slides FROM stations_inventory WHERE id = NEW.inventory_id;
    ELSE
        kind := NEW.scanned_kind;
        item := NEW.scanned_id;
    END IF;
    IF slides IS NOT NULL THEN
        SELECT array_agg(DISTINCT part_id) INTO parts FROM histology_slide WHERE id = ANY(slides);
    ELSIF kind = 'part' THEN
        parts := ARRAY[item];
    ELSIF kind = 'block' THEN
        SELECT ARRAY[part_id] INTO parts FROM histology_block WHERE id = item;
    ELSIF kind = 'slide' THEN
        SELECT ARRAY[part_id] INTO parts FROM histology_slide WHERE id = item;
    END IF;
    PERFORM requisitions_require_material(parts, TG_NAME);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stations_inventory_material AFTER INSERT ON stations_inventory
FOR EACH ROW EXECUTE FUNCTION stations_check_material();
CREATE TRIGGER stations_scan_material AFTER INSERT ON stations_scan
FOR EACH ROW WHEN (NEW.outcome IN ('matched', 'already')) EXECUTE FUNCTION stations_check_material();
CREATE TRIGGER custody_event_material AFTER INSERT ON custody_custodyevent
FOR EACH ROW WHEN (NEW.action <> 'observed') EXECUTE FUNCTION stations_check_material();

CREATE FUNCTION requisitions_check_work_part() RETURNS trigger AS $$
BEGIN
    PERFORM requisitions_require_material(ARRAY[NEW.part_id], TG_NAME);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER processing_expected_material AFTER INSERT ON processing_expected
FOR EACH ROW EXECUTE FUNCTION requisitions_check_work_part();
CREATE TRIGGER stain_runs_expected_material AFTER INSERT ON stain_runs_expected
FOR EACH ROW EXECUTE FUNCTION requisitions_check_work_part();
CREATE TRIGGER stain_runs_slide_material AFTER UPDATE OF stained_at, checked_at ON histology_slide
FOR EACH ROW WHEN ((OLD.stained_at IS NULL AND NEW.stained_at IS NOT NULL)
                OR (OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL))
EXECUTE FUNCTION requisitions_check_work_part();

-- A processing run can always be sealed. Each new count must still be
-- authorized, even if the first matching attempt predates the rejection.
CREATE FUNCTION processing_check_material() RETURNS trigger AS $$
DECLARE
    part bigint;
BEGIN
    IF TG_TABLE_NAME = 'processing_embedding' THEN
        SELECT part_id INTO part FROM histology_block WHERE id = NEW.block_id;
    ELSE
        IF TG_TABLE_NAME = 'processing_attempt' THEN
            IF EXISTS (SELECT 1 FROM stations_scan WHERE id = NEW.scan_id AND outcome = 'stale') THEN
                RETURN NEW;
            END IF;
        END IF;
        SELECT part_id INTO part FROM processing_expected WHERE id = NEW.expected_id;
    END IF;
    PERFORM requisitions_require_material(ARRAY[part], TG_NAME);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER processing_embedding_material AFTER INSERT ON processing_embedding
FOR EACH ROW EXECUTE FUNCTION processing_check_material();
CREATE TRIGGER processing_attempt_material AFTER INSERT ON processing_attempt
FOR EACH ROW EXECUTE FUNCTION processing_check_material();
CREATE TRIGGER processing_member_material AFTER INSERT ON processing_member
FOR EACH ROW EXECUTE FUNCTION processing_check_material();

-- The entry and result guards already hold the run. New activity depends on
-- the chosen row and every count, never on uncounted historical rows. A stale
-- observation or valid abandonment remains possible when a count is blocked.
CREATE FUNCTION stain_runs_check_material() RETURNS trigger AS $$
DECLARE
    ledger bigint;
    selected bigint;
    parts bigint[];
BEGIN
    IF TG_TABLE_NAME = 'stain_runs_result' THEN
        ledger := NEW.run_id;
    ELSE
        IF TG_TABLE_NAME = 'stain_runs_attempt' THEN
            IF EXISTS (SELECT 1 FROM stations_scan WHERE id = NEW.scan_id AND outcome = 'stale') THEN
                RETURN NEW;
            END IF;
        END IF;
        selected := NEW.expected_id;
        SELECT run_id INTO ledger FROM stain_runs_expected WHERE id = selected;
    END IF;
    SELECT array_agg(DISTINCT e.part_id) INTO parts
        FROM stain_runs_expected e LEFT JOIN stain_runs_member m ON m.expected_id = e.id
        WHERE e.run_id = ledger AND (e.id = selected OR m.id IS NOT NULL);
    PERFORM requisitions_require_material(parts, TG_NAME);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_attempt_material AFTER INSERT ON stain_runs_attempt
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_material();
CREATE TRIGGER stain_runs_member_material AFTER INSERT ON stain_runs_member
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_material();
CREATE TRIGGER stain_runs_result_material AFTER INSERT ON stain_runs_result
FOR EACH ROW WHEN (NEW.outcome <> 'abandoned') EXECUTE FUNCTION stain_runs_check_material();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE requisitions_rejectedpart, histology_slide, stations_inventory, stations_scan,
        custody_custodyevent, processing_run, processing_embedding, stain_runs_run
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM requisitions_rejectedpart)
       OR EXISTS (SELECT 1 FROM stations_inventory) OR EXISTS (SELECT 1 FROM stations_scan)
       OR EXISTS (SELECT 1 FROM custody_custodyevent)
       OR EXISTS (SELECT 1 FROM processing_run) OR EXISTS (SELECT 1 FROM processing_embedding)
       OR EXISTS (SELECT 1 FROM stain_runs_run)
    THEN
        RAISE EXCEPTION 'Rejection and bench history must be retained.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER stain_runs_result_material ON stain_runs_result;
DROP TRIGGER stain_runs_member_material ON stain_runs_member;
DROP TRIGGER stain_runs_attempt_material ON stain_runs_attempt;
DROP FUNCTION stain_runs_check_material();
DROP TRIGGER processing_member_material ON processing_member;
DROP TRIGGER processing_attempt_material ON processing_attempt;
DROP TRIGGER processing_embedding_material ON processing_embedding;
DROP FUNCTION processing_check_material();
DROP TRIGGER stain_runs_slide_material ON histology_slide;
DROP TRIGGER stain_runs_expected_material ON stain_runs_expected;
DROP TRIGGER processing_expected_material ON processing_expected;
DROP FUNCTION requisitions_check_work_part();
DROP TRIGGER custody_event_material ON custody_custodyevent;
DROP TRIGGER stations_scan_material ON stations_scan;
DROP TRIGGER stations_inventory_material ON stations_inventory;
DROP FUNCTION stations_check_material();
DROP FUNCTION requisitions_require_material(bigint[], text);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("processing", "0001_initial"),
        ("stain_runs", "0003_rejected_parts"),
    ]
    operations = [migrations.RunSQL(CREATE, DROP)]
