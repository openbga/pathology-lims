"""Activate intake only after deploying the readers and draining old writers.

A case created before this migration has no marker, even if its type changes.
Preserve the existing signed-kind gate and the two cytology routes. All physical
items, placements and initial evidence belong to the inserting transaction.
"""

from django.db import migrations

ROUTE = """
-- cases_case_number_matches already holds the type FOR SHARE.
CREATE FUNCTION consultations_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM catalog_casetype WHERE id = NEW.case_type_id AND kind = 'consultation') THEN
        IF NOT EXISTS (SELECT FROM catalog_casetype WHERE id = NEW.case_type_id AND is_active)
           OR NOT EXISTS (
               SELECT FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
               JOIN auth_group g ON g.id = m.group_id
               WHERE u.id = NEW.received_by_id AND u.is_active AND u.client_id IS NULL
                 AND g.name IN ('admin', 'supervisor', 'pathologist', 'pathologists_assistant',
                     'histotechnologist', 'cytotechnologist', 'client_services', 'billing')
           ) THEN
            RAISE EXCEPTION 'Choose an active consultation type and receiving staff member.'
                USING ERRCODE = 'check_violation';
        END IF;
        INSERT INTO consultations_consultation(case_id) VALUES (NEW.id);
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER consultations_open AFTER INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION consultations_open();

-- Run after cytology_correlation_keep_kind if present so a signed type
-- still explains the existing, stronger restriction.
CREATE FUNCTION consultations_keep_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF EXISTS (SELECT FROM cases_case c JOIN consultations_consultation w ON w.case_id = c.id
               WHERE c.case_type_id = OLD.id) THEN
        RAISE EXCEPTION 'A case type used for outside material keeps its consultation kind.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER keep_consultation_kind BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN (OLD.kind = 'consultation' AND OLD.kind <> NEW.kind)
    EXECUTE FUNCTION consultations_keep_kind();

CREATE FUNCTION consultations_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM consultations_sourcerevision s WHERE s.consultation_id = NEW.case_id
            AND s.sequence = 1 AND s.xmin = NEW.xmin
    ) OR NOT EXISTS (SELECT FROM cases_part WHERE case_id = NEW.case_id)
      OR EXISTS (
        SELECT FROM cases_part p JOIN cases_case c ON c.id = p.case_id
        WHERE c.id = NEW.case_id AND (
            p.created_by_id <> c.created_by_id
            OR NOT EXISTS (SELECT FROM consultations_receiptline l WHERE l.part_id = p.id)
            OR (p.containers IS NOT NULL) <> EXISTS (
                SELECT FROM consultations_receiptline l WHERE l.part_id = p.id AND l.kind = 'tissue'
            )
        )
    ) OR NOT EXISTS (
        SELECT FROM core_auditevent a JOIN cases_case c ON c.id = NEW.case_id
        WHERE a.object_type = 'cases.case' AND a.object_id = c.id::text
          AND a.actor_id = c.created_by_id AND a.action = 'case.accessioned' AND a.xmin = NEW.xmin
    ) THEN
        RAISE EXCEPTION 'Record the source and every part with the consultation.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_complete AFTER INSERT ON consultations_consultation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_complete();

-- Check the exact version pair, including multiple corrections in one transaction.
CREATE FUNCTION consultations_case_edit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM consultations_consultation WHERE case_id = NEW.id) THEN
        RETURN NULL;
    END IF;
    IF (NEW.received_at, NEW.received_by_id) IS DISTINCT FROM (OLD.received_at, OLD.received_by_id)
       OR NOT EXISTS (
            SELECT FROM consultations_sourcerevision s
            JOIN consultations_sourcerevision prior ON prior.id = s.previous_id
            WHERE s.consultation_id = NEW.id AND s.xmin = NEW.xmin AND s.correction_id IS NOT NULL
              AND (prior.site_id, prior.clinician_id, prior.reference)
                    IS NOT DISTINCT FROM (OLD.site_id, OLD.ordering_clinician_id, OLD.submitter_reference)
              AND (s.site_id, s.clinician_id, s.reference)
                    IS NOT DISTINCT FROM (NEW.site_id, NEW.ordering_clinician_id, NEW.submitter_reference)
       ) THEN
        RAISE EXCEPTION 'Keep the arrival and correct the reviewed source with the case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_case_edit AFTER UPDATE ON cases_case
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((NEW.received_at, NEW.received_by_id, NEW.site_id, NEW.ordering_clinician_id,
           NEW.submitter_reference) IS DISTINCT FROM
          (OLD.received_at, OLD.received_by_id, OLD.site_id, OLD.ordering_clinician_id,
           OLD.submitter_reference))
    EXECUTE FUNCTION consultations_case_edit();
"""

SOURCE = r"""
-- Ordinary writers already hold the account, directory and case, in that order.
-- Refuse a conflicting direct insert instead of waiting in reverse order.
CREATE FUNCTION consultations_check_writer(subject bigint, person bigint) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.is_active AND u.client_id IS NULL
          AND g.name IN ('client_services','supervisor','admin')
        FOR SHARE OF u, m NOWAIT;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'An active accessioner must record consultation evidence.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case c JOIN consultations_consultation w ON w.case_id = c.id
        WHERE c.id = subject FOR UPDATE OF c NOWAIT;
    IF NOT FOUND OR NOT stain_runs_open_case(subject) THEN
        RAISE EXCEPTION 'Choose an open consultation.' USING ERRCODE = 'check_violation';
    END IF;
END;
$$;

CREATE FUNCTION consultations_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior consultations_sourcerevision;
    corrected cases_casecorrection;
BEGIN
    PERFORM consultations_check_writer(NEW.consultation_id, NEW.actor_id);
    SELECT * INTO prior FROM consultations_sourcerevision
        WHERE consultation_id = NEW.consultation_id ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> coalesce(prior.sequence, 0) + 1 OR NEW.previous_id IS DISTINCT FROM prior.id
       OR NEW.recorded_at <> statement_timestamp() OR NEW.recorded_at < prior.recorded_at
       OR length(NEW.diagnosis) > 10000 OR normalize(NEW.diagnosis, NFKC) !~ '\S'
       OR translate(NEW.diagnosis, E'\t\r\n', '') ~ '[[:cntrl:]]'
       OR NEW.reference = '' OR NEW.reference ~ '[[:cntrl:]]'
       OR normalize(NEW.reference, NFKC) ~ '^\s|\s$'
       OR length(NEW.reason) > 2000 OR (NEW.sequence > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (NEW.site_id IS NULL) <> (NEW.site_revision IS NULL)
       OR (NEW.reference, NEW.diagnosis, NEW.site_id, NEW.clinician_id, NEW.affiliation_id)
           IS NOT DISTINCT FROM
          (prior.reference, prior.diagnosis, prior.site_id, prior.clinician_id, prior.affiliation_id)
    THEN
        RAISE EXCEPTION 'Keep an ordered original transcription and reasoned changes.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case c JOIN clients_client org ON org.id = c.client_id
        JOIN clients_clinician p ON p.id = c.ordering_clinician_id
        JOIN clients_clinicianaffiliation a ON a.clinician_id = p.id AND a.client_id = org.id
        WHERE c.id = NEW.consultation_id AND c.submitter_reference = NEW.reference
          AND c.site_id IS NOT DISTINCT FROM NEW.site_id
          AND org.id = NEW.client_id AND org.revision = NEW.client_revision
          AND org.is_active AND org.organization_type = 'referring_lab'
          AND p.id = NEW.clinician_id AND p.is_active AND p.revision = NEW.clinician_revision
          AND a.id = NEW.affiliation_id AND a.is_active AND a.revision = NEW.affiliation_revision
          AND (a.site_id IS NULL OR a.site_id = c.site_id)
          AND (NEW.sequence > 1 OR NEW.actor_id = c.created_by_id)
        FOR SHARE OF org, p, a NOWAIT;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review the referring laboratory and pathologist for this order.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.site_id IS NOT NULL THEN
        PERFORM FROM clients_clientsite WHERE id = NEW.site_id AND client_id = NEW.client_id
            AND is_active AND revision = NEW.site_revision FOR SHARE NOWAIT;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Review the active site of the referring laboratory.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF prior.id IS NOT NULL AND (NEW.reference, NEW.site_id, NEW.clinician_id)
       IS DISTINCT FROM (prior.reference, prior.site_id, prior.clinician_id) THEN
        SELECT * INTO corrected FROM cases_casecorrection
            WHERE id = NEW.correction_id AND case_id = NEW.consultation_id AND kind = 'details'
              AND transaction_id = txid_current() AND recorded_by_id = NEW.actor_id
              AND reason = NEW.reason AND recorded_at <= NEW.recorded_at;
        IF NOT FOUND OR EXISTS (
            SELECT FROM (VALUES
                ('submitter_reference', to_jsonb(prior.reference), to_jsonb(NEW.reference)),
                ('site', to_jsonb(prior.site_id), to_jsonb(NEW.site_id)),
                ('ordering_clinician', to_jsonb(prior.clinician_id), to_jsonb(NEW.clinician_id))
            ) f(key, was, now)
            WHERE f.was IS DISTINCT FROM f.now AND (
                NOT (corrected.fields ? f.key)
                OR corrected.before->f.key IS DISTINCT FROM coalesce(f.was, 'null'::jsonb)
                OR corrected.after->f.key IS DISTINCT FROM coalesce(f.now, 'null'::jsonb)
            )
        ) THEN
            RAISE EXCEPTION 'Pair the exact case correction with its source revision.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.correction_id IS NOT NULL THEN
        RAISE EXCEPTION 'Only changed order facts carry a case correction.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_source BEFORE INSERT ON consultations_sourcerevision
    FOR EACH ROW EXECUTE FUNCTION consultations_source();
"""

ITEMS = r"""
CREATE FUNCTION consultations_line() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item_kind text := CASE WHEN NEW.kind = 'tissue' THEN 'part' ELSE NEW.kind END;
    item bigint := coalesce(NEW.block_id, NEW.slide_id, NEW.part_id);
BEGIN
    IF NEW.recorded_at <> statement_timestamp() OR NEW.sequence <> (
        SELECT coalesce(max(sequence), 0) + 1 FROM consultations_receiptline
        WHERE consultation_id = NEW.consultation_id
    ) OR NOT EXISTS (
        SELECT FROM consultations_consultation w JOIN cases_case c ON c.id = w.case_id
        JOIN cases_part p ON p.case_id = c.id
        WHERE c.id = NEW.consultation_id AND p.id = NEW.part_id
          AND w.transaction_id = txid_current() AND c.created_by_id = NEW.actor_id
          AND c.received_at = NEW.received_at AND c.received_by_id = NEW.received_by_id
          AND (NEW.kind <> 'tissue' OR p.containers = 1)
    ) THEN
        RAISE EXCEPTION 'Register each item once in order with its own consultation.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.kind = 'block' AND NOT EXISTS (
        SELECT FROM histology_block b WHERE b.id = NEW.block_id AND b.received
          AND b.part_id = NEW.part_id AND b.created_by_id = NEW.actor_id AND b.withdrawn_at IS NULL
    ) OR NEW.kind = 'slide' AND NOT EXISTS (
        SELECT FROM histology_slide s WHERE s.id = NEW.slide_id AND s.kind = 'received'
          AND s.part_id = NEW.part_id AND s.rejected_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Use the received block or slide of this part.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.kind = 'slide' AND EXISTS (
        SELECT FROM histology_slide WHERE id = NEW.slide_id AND stain_revision_id IS NOT NULL
    ) THEN
        PERFORM FROM histology_slide s JOIN catalog_stainrevision r ON r.id = s.stain_revision_id
            JOIN catalog_stain a ON a.id = r.stain_id
            WHERE s.id = NEW.slide_id AND a.is_active AND NOT EXISTS (
                SELECT FROM catalog_stainrevision later
                WHERE later.stain_id = a.id AND later.sequence > r.sequence
            ) FOR SHARE OF a NOWAIT;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Review the current local request.' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    PERFORM FROM custody_custodyevent e
        JOIN custody_locationrevision r ON r.id = e.destination_id
        JOIN custody_location loc ON loc.id = r.location_id AND loc.revision = r.revision
        WHERE e.id = NEW.placement_id AND e.case_id = NEW.consultation_id AND e.action = 'placed'
          AND e.actor_id = NEW.actor_id AND e.handler_id = NEW.actor_id
          AND e.previous_id IS NULL AND e.item_id = item AND e.kind = item_kind
          AND e.occurred_at BETWEEN NEW.received_at AND NEW.recorded_at
          AND r.is_active AND r.kind <> 'external'
        FOR SHARE OF loc NOWAIT;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Record the first internal placement of this item.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_line BEFORE INSERT ON consultations_receiptline
    FOR EACH ROW EXECUTE FUNCTION consultations_line();

CREATE FUNCTION consultations_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior consultations_receiptrevision;
    original consultations_receiptline;
BEGIN
    SELECT * INTO original FROM consultations_receiptline WHERE id = NEW.line_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Choose a received item.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.sequence = 1 THEN
        IF NEW.actor_id <> original.actor_id THEN
            RAISE EXCEPTION 'Keep the original recorder.' USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        PERFORM consultations_check_writer(original.consultation_id, NEW.actor_id);
        -- The same combination of accession role and patient grant as protected
        -- referral intake, including the direct grant's end.
        IF NOT referrals_source_authority(NEW.actor_id, false) THEN
            RAISE EXCEPTION 'A label correction requires patient information access.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    SELECT * INTO prior FROM consultations_receiptrevision
        WHERE line_id = NEW.line_id ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> coalesce(prior.sequence, 0) + 1 OR NEW.previous_id IS DISTINCT FROM prior.id
       OR NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < greatest(original.recorded_at, prior.recorded_at)
       OR length(NEW.reason) > 2000 OR (NEW.sequence > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (NEW.designation, NEW.marking, NEW.description, NEW.unmarked) IS NOT DISTINCT FROM
          (prior.designation, prior.marking, prior.description, prior.unmarked)
       OR EXISTS (
           SELECT FROM unnest(ARRAY[NEW.designation, NEW.marking, NEW.description]) v
           WHERE v <> '' AND (normalize(v, NFKC) !~ '\S' OR translate(v, E'\t\r\n', '') ~ '[[:cntrl:]]')
       ) THEN
        RAISE EXCEPTION 'Keep the item transcription and each reasoned correction in order.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_revision BEFORE INSERT ON consultations_receiptrevision
    FOR EACH ROW EXECUTE FUNCTION consultations_revision();
"""

AUDIT = """
-- Compare the two inserted rows' xmins, including within a savepoint. Only
-- the immutable revisions hold the source text, never a general event.
CREATE FUNCTION consultations_audit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    facts jsonb;
    action_name text;
    why text := '';
BEGIN
    IF TG_TABLE_NAME = 'consultations_sourcerevision' THEN
        facts := jsonb_build_object(
            'case', NEW.consultation_id, 'sequence', NEW.sequence, 'previous', NEW.previous_id,
            'correction', NEW.correction_id, 'client', NEW.client_id, 'site', NEW.site_id,
            'clinician', NEW.clinician_id, 'affiliation', NEW.affiliation_id
        );
        action_name := 'consultation.source';
        why := NEW.reason;
    ELSIF TG_TABLE_NAME = 'consultations_receiptline' THEN
        IF NOT EXISTS (
            SELECT FROM consultations_receiptrevision r
            WHERE r.line_id = NEW.id AND r.sequence = 1 AND r.xmin = NEW.xmin
        ) OR NOT EXISTS (
            SELECT FROM custody_custodyevent e JOIN core_auditevent a
                ON a.object_type = 'custody.custodyevent' AND a.object_id = e.id::text
            WHERE e.id = NEW.placement_id AND e.xmin = NEW.xmin AND a.xmin = NEW.xmin
              AND a.actor_id = NEW.actor_id AND a.action = 'custody.recorded'
        ) THEN
            RAISE EXCEPTION 'Save the original item evidence and its placement together.'
                USING ERRCODE = 'check_violation';
        END IF;
        facts := jsonb_build_object(
            'case', NEW.consultation_id, 'part', NEW.part_id, 'kind', NEW.kind,
            'item', coalesce(NEW.block_id, NEW.slide_id, NEW.part_id),
            'placement', NEW.placement_id, 'sequence', NEW.sequence
        );
        action_name := 'consultation.received';
    ELSE
        facts := jsonb_build_object('line', NEW.line_id, 'sequence', NEW.sequence,
                                    'previous', NEW.previous_id, 'unmarked', NEW.unmarked);
        action_name := 'consultation.transcribed';
        why := NEW.reason;
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a
        WHERE a.object_type = replace(TG_TABLE_NAME, '_', '.') AND a.object_id = NEW.id::text
          AND a.actor_id = NEW.actor_id AND a.action = action_name AND a.xmin = NEW.xmin
          AND a.reason = why AND a.before = '{}'::jsonb AND a.after = facts
    ) THEN
        RAISE EXCEPTION 'Keep an exact fresh event for each consultation record.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_source_audit AFTER INSERT ON consultations_sourcerevision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_audit();
CREATE CONSTRAINT TRIGGER consultations_line_audit AFTER INSERT ON consultations_receiptline
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_audit();
CREATE CONSTRAINT TRIGGER consultations_revision_audit AFTER INSERT ON consultations_receiptrevision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_audit();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE catalog_casetype, cases_case, consultations_consultation IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM consultations_consultation) THEN
        RAISE EXCEPTION 'Refusing to unapply consultations.0002 while outside material is recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER consultations_revision_audit ON consultations_receiptrevision;
DROP TRIGGER consultations_line_audit ON consultations_receiptline;
DROP TRIGGER consultations_source_audit ON consultations_sourcerevision;
DROP FUNCTION consultations_audit();
DROP TRIGGER consultations_revision ON consultations_receiptrevision;
DROP FUNCTION consultations_revision();
DROP TRIGGER consultations_line ON consultations_receiptline;
DROP FUNCTION consultations_line();
DROP TRIGGER consultations_source ON consultations_sourcerevision;
DROP FUNCTION consultations_source();
DROP FUNCTION consultations_check_writer(bigint, bigint);
DROP TRIGGER consultations_case_edit ON cases_case;
DROP FUNCTION consultations_case_edit();
DROP TRIGGER consultations_complete ON consultations_consultation;
DROP FUNCTION consultations_complete();
DROP TRIGGER keep_consultation_kind ON catalog_casetype;
DROP FUNCTION consultations_keep_kind();
DROP TRIGGER consultations_open ON cases_case;
DROP FUNCTION consultations_open();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("consultations", "0001_initial"),
        ("cases", "0006_consultation_parts"),
        ("histology", "0010_received_material"),
        ("referrals", "0004_sources"),
        ("stain_runs", "0004_material_guards"),
    ]
    operations = [migrations.RunSQL(ROUTE + SOURCE + ITEMS + AUDIT, REVERSE)]
