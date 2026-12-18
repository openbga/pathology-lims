"""Keep new gynecologic cases on direct slides of the recorded kind.

Part and case identities and the accession marker cannot change. The case
lock serializes slide records with history corrections and part rejections.
"""

from django.db import migrations

RULES = """
CREATE FUNCTION histology_gynecology_case(part bigint) RETURNS bigint AS $$
DECLARE
    subject bigint;
BEGIN
    -- The parent keys are deferred. Never mistake a missing parent for a
    -- pre-cutover case when material is written before its source.
    SELECT w.case_id INTO subject FROM cases_part p
        JOIN cases_case c ON c.id = p.case_id
        LEFT JOIN cytology_gynecologyworkflow w ON w.case_id = c.id
        WHERE p.id = part;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Record the case and part before the material.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN subject;
END;
$$ LANGUAGE plpgsql;

-- The 0008 trigger reserves liquid-based slides for non-gynecologic cases.
-- Keep its rules unchanged on every case outside the new route.
DROP TRIGGER histology_cytology_slide ON histology_slide;
CREATE TRIGGER histology_cytology_slide BEFORE INSERT ON histology_slide
    FOR EACH ROW WHEN (NEW.kind <> 'liquid_based' OR histology_gynecology_case(NEW.part_id) IS NULL)
    EXECUTE FUNCTION histology_cytology_material();

CREATE FUNCTION histology_gynecology_material() RETURNS trigger AS $$
DECLARE
    subject bigint := histology_gynecology_case(NEW.part_id);
    preparation text;
BEGIN
    IF subject IS NULL THEN
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME <> 'histology_slide' THEN
        RAISE EXCEPTION 'Gynecologic cases take direct slides only.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    -- Service writers already hold this lock. A direct update holding the
    -- slide must not wait for a writer taking locks in case then slide order.
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = subject FOR UPDATE NOWAIT;
    IF NOT stain_runs_open_case(subject)
       OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = NEW.part_id) THEN
        RAISE EXCEPTION 'Gynecologic slides require an open case and an active part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        -- 0004 and 0006 already make the source, kind and replacement permanent.
        IF NEW.revision < OLD.revision THEN
            RAISE EXCEPTION 'A gynecologic slide keeps its revision in order.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;

    SELECT preparations ->> NEW.part_id::text INTO preparation
        FROM cytology_gynecologyhistory WHERE case_id = subject ORDER BY number DESC LIMIT 1;
    IF NEW.block_id IS NOT NULL OR NEW.kind NOT IN ('smear', 'liquid_based')
       OR NEW.kind IS DISTINCT FROM preparation THEN
        RAISE EXCEPTION 'Use the preparation recorded for this gynecologic part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NOT EXISTS (
        SELECT FROM accounts_user u
        JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = NEW.cut_by_id AND u.client_id IS NULL AND u.is_active
          AND CASE WHEN NEW.replaces_id IS NULL THEN g.name IN ('cytotechnologist', 'admin')
                   ELSE g.name IN ('histotechnologist', 'supervisor', 'admin') END
    ) THEN
        RAISE EXCEPTION 'Check who recorded the gynecologic slide or its replacement.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_gynecology_slide BEFORE INSERT OR UPDATE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_gynecology_material();
CREATE TRIGGER histology_gynecology_block BEFORE INSERT ON histology_block
    FOR EACH ROW EXECUTE FUNCTION histology_gynecology_material();
CREATE TRIGGER histology_gynecology_grossing BEFORE INSERT ON histology_grossing
    FOR EACH ROW EXECUTE FUNCTION histology_gynecology_material();

-- A single statement may add material before the case's AFTER INSERT
-- trigger installs its route. No preparation could have been recorded yet.
CREATE FUNCTION histology_gynecology_accession() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT FROM cases_part p WHERE p.case_id = NEW.case_id AND (
            EXISTS (SELECT FROM histology_grossing WHERE part_id = p.id)
            OR EXISTS (SELECT FROM histology_block WHERE part_id = p.id)
            OR EXISTS (SELECT FROM histology_slide WHERE part_id = p.id)
        )
    ) THEN
        RAISE EXCEPTION 'Record the gynecologic history before any material.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_gynecology_accession BEFORE INSERT ON cytology_gynecologyworkflow
    FOR EACH ROW EXECUTE FUNCTION histology_gynecology_accession();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_gynecologyworkflow IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM cytology_gynecologyworkflow) THEN
        RAISE EXCEPTION 'Refusing to unapply histology.0009 while gynecologic cases use this route.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER histology_gynecology_accession ON cytology_gynecologyworkflow;
DROP FUNCTION histology_gynecology_accession();
DROP TRIGGER histology_gynecology_grossing ON histology_grossing;
DROP TRIGGER histology_gynecology_block ON histology_block;
DROP TRIGGER histology_gynecology_slide ON histology_slide;
DROP FUNCTION histology_gynecology_material();
DROP TRIGGER histology_cytology_slide ON histology_slide;
CREATE TRIGGER histology_cytology_slide BEFORE INSERT ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_cytology_material();
DROP FUNCTION histology_gynecology_case(bigint);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cytology", "0005_gynecology_history"),
        ("histology", "0008_cytology_preparations"),
    ]

    operations = [migrations.RunSQL(RULES, REVERSE)]
