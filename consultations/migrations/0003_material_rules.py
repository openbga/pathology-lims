"""Readiness and the boundary between received material and local work."""

from importlib import import_module

from django.db import migrations

MATERIAL = """
-- Keep the physical check independent of holds, send-backs and order history.
-- A request for local work on an outside slide is identified by its frozen
-- revision. No cut, stain or check is inferred from registration.
CREATE FUNCTION consultations_material_complete(subject bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
    WITH active AS (
        SELECT p.id, p.containers FROM cases_part p
        JOIN consultations_consultation w ON w.case_id = p.case_id
        WHERE p.case_id = subject
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = p.id)
    ), slides AS (
        SELECT s.id, s.part_id, s.block_id, s.kind, s.rejected_at, s.to_cut_again,
               s.stain_revision_id, s.checked_at
        FROM histology_slide s JOIN active a ON a.id = s.part_id
    ), reviewable AS (
        SELECT part_id, block_id FROM slides WHERE rejected_at IS NULL AND kind <> 'unstained'
    )
    SELECT EXISTS (SELECT FROM active)
        AND NOT EXISTS (
            SELECT FROM active a WHERE
                NOT EXISTS (SELECT FROM consultations_receiptline WHERE part_id = a.id)
                OR CASE WHEN a.containers IS NULL
                    THEN NOT EXISTS (SELECT FROM reviewable WHERE part_id = a.id)
                    ELSE NOT EXISTS (SELECT FROM histology_grossing WHERE part_id = a.id)
                END
        )
        AND NOT EXISTS (
            SELECT FROM histology_block b JOIN active a ON a.id = b.part_id
            WHERE b.withdrawn_at IS NULL AND CASE WHEN b.received
                THEN NOT EXISTS (SELECT FROM reviewable WHERE block_id = b.id)
                ELSE NOT EXISTS (SELECT FROM slides WHERE block_id = b.id)
            END
        )
        AND NOT EXISTS (
            SELECT FROM slides s WHERE
                (s.rejected_at IS NULL AND s.stain_revision_id IS NOT NULL AND s.checked_at IS NULL)
                OR (s.to_cut_again AND NOT EXISTS (
                    SELECT FROM histology_slide WHERE replaces_id = s.id
                ))
        );
$$;

-- A physical source for local work is either a tissue container or a block.
-- Existing checks retain slide ancestry, numbering and each recorded step.
CREATE FUNCTION consultations_local_material() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    tissue boolean;
BEGIN
    SELECT c.case_id, p.containers IS NOT NULL INTO subject, tissue
        FROM cases_part p JOIN consultations_consultation c ON c.case_id = p.case_id
        WHERE p.id = NEW.part_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = subject FOR UPDATE NOWAIT;
    IF NOT stain_runs_open_case(subject)
       OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = NEW.part_id) THEN
        RAISE EXCEPTION 'Local work requires an open case and an active part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF TG_TABLE_NAME = 'histology_slide' THEN
        IF (TG_OP = 'UPDATE' AND (
            (NEW.stained_at IS DISTINCT FROM OLD.stained_at
                AND NOT further_work_staff(NEW.stained_by_id, true, false))
            OR (NEW.checked_at IS DISTINCT FROM OLD.checked_at
                AND NOT further_work_staff(NEW.checked_by_id, true, false))
            OR (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at
                AND NOT further_work_staff(NEW.rejected_by_id, true, false))
        )) OR (TG_OP = 'INSERT' AND NEW.kind <> 'received'
                AND NOT further_work_staff(NEW.cut_by_id, true, false)) THEN
            RAISE EXCEPTION 'Check the staff member who recorded this slide step.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF NEW.kind = 'received' THEN
            IF NEW.to_cut_again AND NEW.block_id IS NULL THEN
                RAISE EXCEPTION 'A received slide needs a source block for a local recut.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
        ELSIF NOT tissue AND NEW.block_id IS NULL THEN
            RAISE EXCEPTION 'A grouping cannot supply a local preparation.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        ELSIF NEW.replaces_id IS NOT NULL AND NEW.kind <> 'recut' AND EXISTS (
            SELECT FROM histology_slide WHERE id = NEW.replaces_id AND kind = 'received'
        ) THEN
            RAISE EXCEPTION 'A local replacement for a received slide must be a recut.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF NEW.block_id IS NOT NULL AND EXISTS (
            SELECT FROM histology_block WHERE id = NEW.block_id AND withdrawn_at IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'A withdrawn block cannot supply a slide.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'histology_block' THEN
        IF TG_OP = 'UPDATE' THEN
            IF NEW.withdrawn_at IS NOT NULL AND EXISTS (
                SELECT FROM histology_slide WHERE block_id = NEW.id
            ) THEN
                RAISE EXCEPTION 'A block with slides cannot be withdrawn.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.received THEN
            RETURN NEW;
        END IF;
        IF NOT EXISTS (SELECT FROM histology_grossing
                       WHERE part_id = NEW.part_id AND submission <> 'none') THEN
            RAISE EXCEPTION 'A local block requires its tissue submission.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    IF NOT tissue OR EXISTS (
        SELECT FROM requisitions_deficiency d
        WHERE d.case_id = subject AND (d.part_id IS NULL OR d.part_id = NEW.part_id)
          AND d.holding AND NOT EXISTS (
              SELECT FROM requisitions_decision WHERE deficiency_id = d.id
          )
    ) THEN
        RAISE EXCEPTION 'Grossing and adding blocks require a tissue container without a hold.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_grossing BEFORE INSERT ON histology_grossing
    FOR EACH ROW EXECUTE FUNCTION consultations_local_material();
CREATE TRIGGER consultations_block BEFORE INSERT OR UPDATE OF withdrawn_at ON histology_block
    FOR EACH ROW EXECUTE FUNCTION consultations_local_material();
CREATE TRIGGER consultations_slide BEFORE INSERT OR UPDATE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION consultations_local_material();

CREATE FUNCTION consultations_handoff_valid() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM consultations_consultation WHERE case_id = NEW.case_id) THEN
        RETURN NEW;
    END IF;
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE NOWAIT;
    IF NOT stain_runs_open_case(NEW.case_id) OR NOT consultations_material_complete(NEW.case_id)
       OR (TG_OP = 'INSERT' AND further_work_open(NEW.case_id)) THEN
        RAISE EXCEPTION 'Review the remaining material before this handoff.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_handoff BEFORE INSERT OR UPDATE OF resolved_at ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION consultations_handoff_valid();

-- An incoming block is already registered as a block. An incoming slide
-- is never part of a local cut. Assembly can still verify every review slide.
CREATE FUNCTION consultations_station_valid() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.scanned_kind = 'part' AND EXISTS (
        SELECT FROM cases_part WHERE id = NEW.scanned_id AND containers IS NULL
    )) OR (NEW.source_kind = 'part' AND EXISTS (
        SELECT FROM cases_part WHERE id = NEW.source_id AND containers IS NULL
    )) OR (NEW.station IN ('grossing', 'processing', 'embedding')
        AND NEW.scanned_kind = 'block' AND EXISTS (
            SELECT FROM histology_block WHERE id = NEW.scanned_id AND received
        )) OR (NEW.scanned_kind = 'slide' AND EXISTS (
            SELECT FROM histology_slide WHERE id = NEW.scanned_id AND kind = 'received'
              AND (NEW.station = 'microtomy' OR
                   (NEW.station = 'staining' AND stain_revision_id IS NULL))
        )) THEN
        RAISE EXCEPTION 'Verify a physical item at an applicable station.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_station BEFORE INSERT ON stations_scan
    FOR EACH ROW WHEN (NEW.outcome IN ('matched', 'already', 'found'))
    EXECUTE FUNCTION consultations_station_valid();

CREATE FUNCTION consultations_local_cassette() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM histology_block WHERE id = NEW.block_id AND received) THEN
        RAISE EXCEPTION 'A received block cannot be registered as a local cassette.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_processing BEFORE INSERT ON processing_expected
    FOR EACH ROW EXECUTE FUNCTION consultations_local_cassette();
CREATE TRIGGER consultations_embedding BEFORE INSERT ON processing_embedding
    FOR EACH ROW EXECUTE FUNCTION consultations_local_cassette();
"""


def previous(sql, name):
    """Preserve the original guard, including the lock and permission checks."""
    start = sql.index(f"CREATE FUNCTION {name}(")
    end = sql.index(";", sql.index("$$ LANGUAGE", start)) + 1
    return sql[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1) + "\n"


HISTORY = import_module("further_work.migrations.0002_history").CREATE
PANELS = import_module("further_work.migrations.0003_panel_orders").CREATE
OLD_ORDER = previous(HISTORY, "further_work_order_valid")
OLD_PANEL = previous(PANELS, "further_panel_current")
OLD_READY = previous(HISTORY, "further_work_ready")
SURGICAL = "t.kind = 'surgical'"
ROUTES = """(t.kind = 'surgical' OR EXISTS (
            SELECT FROM consultations_consultation WHERE case_id = c.id
        ))"""
ORDER = (
    OLD_ORDER.replace(SURGICAL, ROUTES)
    .replace(
        "Further work requires a surgical case.",
        "Select a surgical case or an incoming consultation.",
    )
    .replace(
        "AND part_id = NEW.part_id AND rejected_at IS NULL;",
        """AND part_id = NEW.part_id AND rejected_at IS NULL
          AND (kind <> 'received' OR block_id IS NOT NULL);""",
    )
)
PANEL = OLD_PANEL.replace(SURGICAL, ROUTES).replace(
    "Select a part on a surgical case.", "Select a surgical case or an incoming consultation."
)
READY = OLD_READY.replace(
    "SELECT further_work_open(subject) OR (",
    """SELECT further_work_open(subject) OR CASE
        WHEN EXISTS (SELECT FROM consultations_consultation WHERE case_id = subject)
        THEN consultations_material_complete(subject) AND NOT EXISTS (
            SELECT FROM histology_sendback WHERE case_id = subject AND resolved_at IS NULL
        )
        ELSE (""",
).replace("    );\n$$ LANGUAGE", "    ) END;\n$$ LANGUAGE")

if (
    ROUTES not in ORDER
    or ROUTES not in PANEL
    or "kind <> 'received'" not in ORDER
    or "END;" not in READY
):
    raise RuntimeError("Expected the original further work guards.")


DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE consultations_consultation IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM consultations_consultation) THEN
        RAISE EXCEPTION 'Refusing to remove material rules while consultations exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER consultations_embedding ON processing_embedding;
DROP TRIGGER consultations_processing ON processing_expected;
DROP FUNCTION consultations_local_cassette();
DROP TRIGGER consultations_station ON stations_scan;
DROP FUNCTION consultations_station_valid();
DROP TRIGGER consultations_handoff ON histology_sendback;
DROP FUNCTION consultations_handoff_valid();
DROP TRIGGER consultations_slide ON histology_slide;
DROP TRIGGER consultations_block ON histology_block;
DROP TRIGGER consultations_grossing ON histology_grossing;
DROP FUNCTION consultations_local_material();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("consultations", "0002_intake_rules"),
        ("further_work", "0003_panel_orders"),
        ("referrals", "0004_sources"),
    ]

    operations = [
        migrations.RunSQL(
            MATERIAL + READY + ORDER + PANEL,
            DROP
            + OLD_ORDER
            + OLD_PANEL
            + OLD_READY
            + "DROP FUNCTION consultations_material_complete(bigint);",
        ),
    ]
