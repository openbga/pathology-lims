"""Freeze outside consultation facts once, at the original signature.

Only marked consultations use this projection. Later signatures use the existing
shared-field checks and cannot change the outside number or received inventory.
"""

from django.db import migrations

PROJECTION = """
-- Reuse the exact affiliation that was recorded. A whole-organization link
-- can cover the order's site, but never bypasses the site's own active check.
CREATE FUNCTION reports_consultation_party(subject bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object(
        'client', jsonb_build_object('name', org.name, 'site', site.name),
        'clinician', concat_ws(' ', nullif(p.given_names, ''), p.family_name) ||
            CASE WHEN p.credentials = '' THEN '' ELSE ', ' || p.credentials END
    ) FROM cases_case c
    JOIN LATERAL (SELECT * FROM consultations_sourcerevision WHERE consultation_id = c.id
                  ORDER BY sequence DESC LIMIT 1) s ON true
    JOIN clients_client org ON org.id = s.client_id
    LEFT JOIN clients_clientsite site ON site.id = s.site_id
    JOIN clients_clinician p ON p.id = s.clinician_id
    JOIN clients_clinicianaffiliation a ON a.id = s.affiliation_id
    WHERE c.id = subject AND c.submitter_reference = s.reference
      AND c.client_id = org.id AND org.is_active AND org.organization_type = 'referring_lab'
      AND c.ordering_clinician_id = p.id AND p.is_active
      AND c.site_id IS NOT DISTINCT FROM s.site_id
      AND (s.site_id IS NULL OR (site.is_active AND site.client_id = org.id))
      AND a.is_active AND a.client_id = org.id AND a.clinician_id = p.id
      AND (a.site_id IS NULL OR a.site_id = s.site_id);
$$;

-- Freeze receipt revision numbers, never their protected wording. The current
-- location, carrier and subsequent returns are separate custody facts.
CREATE FUNCTION reports_consultation_projection(subject bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    WITH groups AS (
        SELECT p.sequence, p.designator, jsonb_agg(jsonb_build_object(
            'identifier', c.number || '-' || p.designator || coalesce(b.number::text, parent.number::text, '')
                || CASE WHEN s.id IS NULL THEN '' ELSE '-' || s.number END,
            'kind', CASE l.kind WHEN 'tissue' THEN 'Tissue container'
                WHEN 'block' THEN 'Block' ELSE 'Slide' END,
            'revision', (SELECT max(sequence) FROM consultations_receiptrevision WHERE line_id = l.id),
            'status', CASE WHEN j.part_id IS NOT NULL THEN 'Part rejected'
                WHEN s.rejected_at IS NOT NULL THEN 'Rejected'
                WHEN b.withdrawn_at IS NOT NULL THEN 'Withdrawn' ELSE 'Received' END
        ) ORDER BY l.sequence) AS items
        FROM consultations_receiptline l
        JOIN cases_case c ON c.id = l.consultation_id JOIN cases_part p ON p.id = l.part_id
        LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
        LEFT JOIN histology_block b ON b.id = l.block_id
        LEFT JOIN histology_slide s ON s.id = l.slide_id
        LEFT JOIN histology_block parent ON parent.id = s.block_id
        WHERE l.consultation_id = subject GROUP BY p.sequence, p.designator
    )
    SELECT jsonb_build_object(
        'format', 'pl.consultation/1', 'reference', source.reference,
        'source_revision', source.sequence,
        'parts', (SELECT jsonb_agg(jsonb_build_object('designator', designator, 'items', items)
                                   ORDER BY sequence) FROM groups)
    ) FROM consultations_sourcerevision source WHERE consultation_id = subject
    ORDER BY source.sequence DESC LIMIT 1;
$$;

-- The case lock orders every source correction, receipt revision and local
-- work event. Hold the physical rows in the same order during review and issue.
CREATE FUNCTION reports_consultation_lock(subject bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM cases_part WHERE case_id = subject ORDER BY sequence FOR SHARE;
    PERFORM FROM histology_block b JOIN cases_part p ON p.id = b.part_id
        WHERE p.case_id = subject ORDER BY b.id FOR SHARE OF b;
    PERFORM FROM histology_slide s JOIN cases_part p ON p.id = s.part_id
        WHERE p.case_id = subject ORDER BY s.id FOR SHARE OF s;
END;
$$;

CREATE FUNCTION reports_consultation_recorded_at(subject bigint)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT greatest(
        -- Includes ordinary case corrections, assignments, handoffs, holds and slide history.
        reports_cytology_recorded_at(subject),
        (SELECT max(recorded_at) FROM consultations_sourcerevision WHERE consultation_id = subject),
        (SELECT max(greatest(l.recorded_at, r.recorded_at)) FROM consultations_receiptline l
            JOIN consultations_receiptrevision r ON r.line_id = l.id WHERE l.consultation_id = subject),
        (SELECT max(greatest(o.ordered_at, e.recorded_at)) FROM further_work_order o
            LEFT JOIN further_work_event e ON e.order_id = o.id WHERE o.case_id = subject)
    );
$$;
"""

RULES = r"""
-- Runs after the history guard has taken the case lock at READ COMMITTED
-- and the call log guard has checked the JSON for duplicate keys.
CREATE FUNCTION reports_reportversion_reviewed_consultation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    document jsonb := NEW.content::jsonb;
    original json := NEW.content::json;
    copied json := coalesce(original #> '{addition,original}', original #> '{amendment,preserved}');
    party jsonb;
    section jsonb := document -> 'consultation';
BEGIN
    SELECT w.case_id INTO subject FROM reports_report r
        JOIN consultations_consultation w ON w.case_id = r.case_id WHERE r.id = NEW.report_id;
    IF NOT FOUND THEN
        IF document ? 'consultation' THEN
            RAISE EXCEPTION 'Only a consultation on received material can include this section.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    IF NOT further_work_staff(NEW.signed_by_id, false, true)
       OR NOT reports_call_staff(NEW.signed_by_id, document #>> '{signature,signer,name}',
                                 ARRAY['pathologist']) THEN
        RAISE EXCEPTION 'Check the signing pathologist and current sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- jsonb equality alone accepts a fractional or exponential spelling of an integer.
    IF (original #> '{signature,signer,id}')::text IS DISTINCT FROM NEW.signed_by_id::text
       OR (original #> '{version,sequence}')::text IS DISTINCT FROM NEW.sequence::text
       OR (copied #> '{version,sequence}')::text !~ '^[1-9][0-9]*$'
       OR (copied #> '{signature,signer,id}')::text !~ '^(0|-?[1-9][0-9]*)$'
       OR (original #> '{consultation,source_revision}')::text ~ '^[1-9][0-9]*$' IS NOT TRUE
       OR EXISTS (
           SELECT FROM json_array_elements(original #> '{consultation,parts}') p,
                       json_array_elements(p -> 'items') i
           WHERE (i -> 'revision')::text ~ '^[1-9][0-9]*$' IS NOT TRUE
       ) THEN
        RAISE EXCEPTION 'Keep the exact consultation, receipt revisions and signature.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- reports_reportversion_supplements compares all shared fields to the signed
    -- source and only permits the existing amendment fields. Never consult live
    -- material or directory rows for a later issue.
    IF NEW.kind <> 'original' THEN
        RETURN NEW;
    END IF;
    -- The application holds these before the case. Other writers must not wait
    -- in reverse order for a concurrent directory correction.
    PERFORM FROM consultations_sourcerevision s
        JOIN clients_client org ON s.client_id = org.id
        JOIN clients_clinician p ON s.clinician_id = p.id
        JOIN clients_clinicianaffiliation a ON s.affiliation_id = a.id
        WHERE s.consultation_id = subject ORDER BY s.sequence DESC LIMIT 1
        FOR SHARE OF org, p, a NOWAIT;
    PERFORM FROM clients_clientsite WHERE id = (SELECT site_id FROM cases_case WHERE id = subject)
        FOR SHARE NOWAIT;
    party := reports_consultation_party(subject);
    PERFORM reports_consultation_lock(subject);
    IF party IS NULL OR document -> 'client' IS DISTINCT FROM party -> 'client'
       OR document -> 'clinician' IS DISTINCT FROM party -> 'clinician'
       OR NOT stain_runs_open_case(subject) OR NOT consultations_material_complete(subject)
       OR further_work_open(subject)
       OR EXISTS (SELECT FROM histology_sendback WHERE case_id = subject AND resolved_at IS NULL)
       OR EXISTS (SELECT FROM requisitions_deficiency d WHERE d.case_id = subject AND d.holding
                  AND NOT EXISTS (SELECT FROM requisitions_decision WHERE deficiency_id = d.id))
       OR NEW.signed_at < reports_consultation_recorded_at(subject)
       OR NEW.signed_by_id IS DISTINCT FROM (
           SELECT pathologist_id FROM signout_assignment WHERE case_id = subject
           ORDER BY sequence DESC LIMIT 1
       ) OR EXISTS (
           SELECT FROM cases_part p WHERE p.case_id = subject
           AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
           AND NOT EXISTS (
               SELECT FROM signout_diagnosispart l JOIN signout_diagnosis d ON d.id = l.diagnosis_id
               WHERE l.part_id = p.id AND l.released_at IS NULL
                 AND d.case_id = subject AND d.removed_at IS NULL
           )
       ) THEN
        RAISE EXCEPTION 'Check the referring party, assignment, remaining work and diagnoses.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF section IS DISTINCT FROM reports_consultation_projection(subject)
       OR document -> 'parts' IS DISTINCT FROM reports_cytology_parts(subject)
       OR document -> 'diagnoses' IS DISTINCT FROM reports_cytology_diagnoses(subject)
       OR document -> 'signature' IS DISTINCT FROM jsonb_build_object(
           'meaning', 'Signed out', 'signed_at', document #> '{signature,signed_at}',
           'signer', jsonb_build_object('id', NEW.signed_by_id,
                                       'name', document #>> '{signature,signer,name}')
       ) OR (document - ARRAY['format','version','signature','laboratory','case','patient',
                               'client','clinician','parts','diagnoses','consultation','markers',
                               'call_log']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Include exactly the reviewed outside inventory and local findings.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception OR lock_not_available THEN
    RAISE EXCEPTION 'Review the current consultation before signing.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_reportversion_reviewed_consultation BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_reviewed_consultation();

CREATE FUNCTION reports_consultation_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM consultations_consultation WHERE case_id = NEW.case_id) THEN
        PERFORM cases_require_read_committed();
        PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
        IF NOT stain_runs_open_case(NEW.case_id)
           OR NOT further_work_staff(NEW.pathologist_id, false, false) THEN
            RAISE EXCEPTION 'Assign an open consultation to an active pathologist.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_consultation_assignment BEFORE INSERT ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION reports_consultation_assignment();

CREATE FUNCTION reports_consultation_amendment_author() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        JOIN consultations_consultation w ON w.case_id = r.case_id WHERE v.id = NEW.source_id
    ) AND NOT further_work_staff(NEW.saved_by_id, false, true) THEN
        RAISE EXCEPTION 'Saving this amendment requires a pathologist with sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_consultation_amendment_author BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_consultation_amendment_author();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
               JOIN consultations_consultation w ON w.case_id = r.case_id) THEN
        RAISE EXCEPTION 'Refusing to remove consultation release rules with signed consultations.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER reports_consultation_amendment_author ON reports_amendmentrevision;
DROP FUNCTION reports_consultation_amendment_author();
DROP TRIGGER reports_consultation_assignment ON signout_assignment;
DROP FUNCTION reports_consultation_assignment();
DROP TRIGGER reports_reportversion_reviewed_consultation ON reports_reportversion;
DROP FUNCTION reports_reportversion_reviewed_consultation();
DROP FUNCTION reports_consultation_recorded_at(bigint);
DROP FUNCTION reports_consultation_lock(bigint);
DROP FUNCTION reports_consultation_projection(bigint);
DROP FUNCTION reports_consultation_party(bigint);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0022_rescreen_release"),
        ("consultations", "0004_returns"),
    ]
    operations = [migrations.RunSQL(PROJECTION + RULES, DROP)]
