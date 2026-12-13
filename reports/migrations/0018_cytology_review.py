"""Freeze the preparation review at original issue. Never rebuild an earlier issue.

The case lock serializes every screening and material change. Only a marked
case takes the new route. Existing issued documents and signatures are untouched.
"""

from importlib import import_module

from django.db import migrations

FIELDS = import_module("reports.migrations.0012_named_collection_time").UPDATED
SUPPLEMENTS = import_module("reports.migrations.0017_referral_summaries").ISSUE

PROJECTION = r"""
-- Original issue already holds the case. Take the same ordered locks for
-- writers outside the application. Each append also takes this case lock.
CREATE FUNCTION reports_cytology_lock(subject bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM FROM cases_part WHERE case_id = subject ORDER BY sequence FOR SHARE;
    PERFORM FROM histology_block b JOIN cases_part p ON p.id = b.part_id
        WHERE p.case_id = subject ORDER BY b.id FOR SHARE OF b;
    PERFORM FROM histology_slide s JOIN cases_part p ON p.id = s.part_id
        WHERE p.case_id = subject ORDER BY s.id FOR SHARE OF s;
    PERFORM FROM cytology_partrecord a WHERE a.case_id = subject
        AND NOT EXISTS (SELECT FROM cytology_partrecord n WHERE n.previous_id = a.id)
        ORDER BY a.id FOR SHARE;
    PERFORM FROM cytology_screening h WHERE h.case_id = subject
        AND NOT EXISTS (SELECT FROM cytology_screening n WHERE n.previous_id = h.id)
        ORDER BY h.id FOR SHARE;
END;
$$;

CREATE FUNCTION reports_cytology_recorded_at(subject bigint)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT greatest(
        (SELECT max(recorded_at) FROM cytology_partrecord WHERE case_id = subject),
        (SELECT max(recorded_at) FROM cytology_screening WHERE case_id = subject),
        (SELECT max(recorded_at) FROM cases_casecorrection WHERE case_id = subject),
        (SELECT max(assigned_at) FROM signout_assignment WHERE case_id = subject),
        (SELECT max(greatest(sent_at, resolved_at)) FROM histology_sendback WHERE case_id = subject),
        (SELECT max(greatest(i.raised_at, d.decided_at))
            FROM requisitions_deficiency i LEFT JOIN requisitions_decision d ON d.deficiency_id = i.id
            WHERE i.case_id = subject),
        (SELECT max(r.recorded_at) FROM referrals_dispatchrevision r
            JOIN referrals_dispatch d ON d.id = r.dispatch_id WHERE d.case_id = subject),
        (SELECT max(t.recorded_at) FROM referrals_returnattempt t
            JOIN referrals_dispatchline l ON l.id = t.line_id
            JOIN referrals_dispatch d ON d.id = l.dispatch_id WHERE d.case_id = subject),
        (SELECT max(g.grossed_at) FROM histology_grossing g
            JOIN cases_part p ON p.id = g.part_id WHERE p.case_id = subject),
        (SELECT max(greatest(s.cut_at, s.stained_at, s.checked_at, s.rejected_at))
            FROM histology_slide s JOIN cases_part p ON p.id = s.part_id WHERE p.case_id = subject),
        (SELECT max(greatest(b.created_at, b.withdrawn_at))
            FROM histology_block b JOIN cases_part p ON p.id = b.part_id WHERE p.case_id = subject)
    );
$$;

-- Both callers first require current screening. Its immutable child rows
-- name the exact checked roster, even if other slides were set aside.
CREATE FUNCTION reports_cytology_projection(subject bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    WITH preparations AS (
        SELECT p.sequence, p.designator, a.adequacy, b.id IS NOT NULL AS block,
               coalesce(s.number, b.number) AS position,
               jsonb_build_object(
                   'code', p.designator || coalesce('-' || s.number, b.number::text),
                   'kind', CASE s.kind
                       WHEN 'touch' THEN 'Touch preparation'
                       WHEN 'smear' THEN 'Smear'
                       WHEN 'liquid_based' THEN 'Liquid-based preparation'
                       WHEN 'cytospin' THEN 'Cytospin'
                       ELSE 'Cell block' END,
                   'slides', CASE WHEN b.id IS NULL THEN '[]'::jsonb ELSE (
                       SELECT jsonb_agg(p.designator || b.number || '-' || c.number ORDER BY c.number)
                       FROM cytology_screeningslide r JOIN histology_slide c ON c.id = r.slide_id
                       WHERE r.screening_id = i.head_id
                   ) END
               ) AS body
        FROM cytology_screen_preparations(subject) i
        JOIN cases_part p ON p.id = i.part_id
        JOIN cytology_partrecord a ON a.id = i.part_record_id
        LEFT JOIN histology_slide s ON s.id = i.slide_id
        LEFT JOIN histology_block b ON b.id = i.block_id
        WHERE i.active AND i.covered
    ), parts AS (
        SELECT sequence, jsonb_build_object(
            'designator', designator, 'adequacy', adequacy,
            'preparations', jsonb_agg(body ORDER BY block, position)
        ) AS part FROM preparations GROUP BY sequence, designator, adequacy
    )
    SELECT jsonb_build_object('format', 'pl.cytology/1', 'parts', jsonb_agg(part ORDER BY sequence))
    FROM parts;
$$;

-- The source stays in the ordinary part entry. Verify the full roster,
-- including any excluded part and its recorded disposition. A rejected
-- part supplies no preparation and cannot substitute for an active one.
CREATE FUNCTION reports_cytology_parts(subject bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_agg(jsonb_build_object(
        'designator', p.designator, 'site', p.site_text,
        'laterality', CASE p.laterality WHEN 'left' THEN 'Left' WHEN 'right' THEN 'Right'
            WHEN 'both' THEN 'Both sides' WHEN 'midline' THEN 'Midline'
            WHEN 'not_applicable' THEN 'Not applicable' ELSE '' END,
        'gross', coalesce(g.description, '')
    ) || CASE WHEN j.part_id IS NULL THEN '{}'::jsonb ELSE '{"rejected":true}'::jsonb END
      || CASE WHEN failures.entries IS NULL THEN '{}'::jsonb
              ELSE jsonb_build_object('dispositions', failures.entries) END
      ORDER BY p.sequence)
    FROM cases_part p LEFT JOIN histology_grossing g ON g.part_id = p.id
    LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object(
            'outcome', CASE d.outcome WHEN 'accept' THEN 'Accepted'
                WHEN 'relabel' THEN 'Relabelled' WHEN 'reject' THEN 'Rejected' END,
            'condition', d.condition, 'disposition', d.disposition
        ) ORDER BY d.decided_at, d.id) AS entries
        FROM requisitions_decision d JOIN requisitions_deficiency i ON i.id = d.deficiency_id
        WHERE i.case_id = subject AND p.designator = ANY(d.parts) AND d.condition <> ''
    ) failures ON true WHERE p.case_id = subject;
$$;

CREATE FUNCTION reports_cytology_diagnoses(subject bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_agg(body ORDER BY first_part)
    FROM (
        SELECT min(p.sequence) AS first_part, jsonb_build_object(
            'parts', jsonb_agg(p.designator ORDER BY p.sequence),
            'diagnosis', d.text, 'microscopic', d.microscopic, 'comment', d.comment
        ) AS body
        FROM signout_diagnosis d JOIN signout_diagnosispart l ON l.diagnosis_id = d.id
        JOIN cases_part p ON p.id = l.part_id
        WHERE d.case_id = subject AND d.removed_at IS NULL AND l.released_at IS NULL
        GROUP BY d.id
    ) groups;
$$;
"""

RELEASE = r"""
-- Fires after reports_reportversion_follows_history and log_agrees. The
-- case is locked at READ COMMITTED and the JSON has unique keys throughout.
CREATE FUNCTION reports_reportversion_reviewed_cytology() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    document jsonb := NEW.content::jsonb;
    original json := NEW.content::json;
    copied json;
    expected jsonb;
BEGIN
    SELECT w.case_id INTO subject FROM reports_report r
        JOIN cytology_workflow w ON w.case_id = r.case_id WHERE r.id = NEW.report_id;
    IF NOT FOUND THEN
        IF document ? 'cytology' THEN
            RAISE EXCEPTION 'Only a case on the cytology workflow can include this review.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    IF NOT further_work_staff(NEW.signed_by_id, false, true)
       OR NOT reports_call_staff(NEW.signed_by_id, document #>> '{signature,signer,name}',
                                 ARRAY['pathologist']) THEN
        RAISE EXCEPTION 'Review the pathologist and the current sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    -- jsonb treats 1.0 and 1e0 as equal to 1. Check integer tokens before
    -- comparing the entire original section or its inherited signed copy.
    copied := coalesce(original #> '{addition,original}', original #> '{amendment,preserved}');
    IF (original #> '{cytology,review,signer,id}')::text ~ '^(0|-?[1-9][0-9]*)$' IS NOT TRUE
       OR (original #> '{signature,signer,id}')::text IS DISTINCT FROM NEW.signed_by_id::text
       OR (original #> '{version,sequence}')::text IS DISTINCT FROM NEW.sequence::text
       OR (copied #> '{version,sequence}')::text !~ '^[1-9][0-9]*$'
       OR (copied #> '{signature,signer,id}')::text !~ '^(0|-?[1-9][0-9]*)$' THEN
        RAISE EXCEPTION 'Keep the exact cytology review, version numbers and signatures.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- The supplement trigger compares every shared field to the latest
    -- signed source, including any allowed and attributed correction below.
    IF NEW.kind <> 'original' THEN
        RETURN NEW;
    END IF;

    PERFORM reports_cytology_lock(subject);
    IF NOT stain_runs_open_case(subject) OR NOT cytology_screen_ready(subject)
       OR NEW.signed_at < reports_cytology_recorded_at(subject)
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
        RAISE EXCEPTION 'Check the assignment, preparation screenings and diagnoses before sign-out.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    expected := reports_cytology_projection(subject) || jsonb_build_object(
        'review', jsonb_build_object(
            'version', NEW.number, 'signer', document #> '{signature,signer}',
            'signed_at', document #> '{signature,signed_at}'
        )
    );
    IF document -> 'cytology' IS DISTINCT FROM expected
       OR document -> 'parts' IS DISTINCT FROM reports_cytology_parts(subject)
       OR document -> 'diagnoses' IS DISTINCT FROM reports_cytology_diagnoses(subject)
       OR document -> 'signature' IS DISTINCT FROM jsonb_build_object(
           'meaning', 'Signed out', 'signed_at', document #> '{signature,signed_at}',
           'signer', jsonb_build_object('id', NEW.signed_by_id,
                                       'name', document #>> '{signature,signer,name}')
       ) OR (document - ARRAY['format','version','signature','laboratory','case','patient',
                               'client','clinician','parts','diagnoses','cytology','markers',
                               'call_log']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Include exactly the reviewed parts, preparations, adequacy and signer.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Keep the cytology review in its recorded form.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_reportversion_reviewed_cytology BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_reviewed_cytology();

-- Keep assignments and the reviewed roster closed to other writers too.
-- A writer already holding a material row cannot wait in reverse lock order.
CREATE FUNCTION reports_cytology_open_work() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
BEGIN
    IF TG_TABLE_NAME IN ('signout_assignment', 'histology_sendback') THEN
        subject := NEW.case_id;
    ELSE
        SELECT case_id INTO subject FROM cases_part WHERE id = NEW.part_id;
    END IF;
    IF EXISTS (SELECT FROM cytology_workflow WHERE case_id = subject) THEN
        PERFORM cases_require_read_committed();
        PERFORM FROM cases_case WHERE id = subject FOR UPDATE NOWAIT;
        IF NOT stain_runs_open_case(subject) THEN
            RAISE EXCEPTION 'A closed cytology case cannot take more preparation or review work.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_cytology_open_work BEFORE UPDATE ON histology_block
    FOR EACH ROW EXECUTE FUNCTION reports_cytology_open_work();
CREATE TRIGGER reports_cytology_open_work BEFORE UPDATE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION reports_cytology_open_work();
CREATE TRIGGER reports_cytology_open_work BEFORE INSERT ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION reports_cytology_open_work();
CREATE TRIGGER reports_cytology_open_work BEFORE INSERT OR UPDATE ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION reports_cytology_open_work();

CREATE FUNCTION reports_cytology_amendment_author() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        JOIN cytology_workflow w ON w.case_id = r.case_id WHERE v.id = NEW.source_id
    ) AND NOT further_work_staff(NEW.saved_by_id, false, true) THEN
        RAISE EXCEPTION 'Saving this amendment requires a pathologist with sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_cytology_amendment_author BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_cytology_amendment_author();
"""

# Extend the field list used by 0013, 0015 and 0017. Keep the named-zone
# rule in 0012 and every previous optional-section check, in both directions.
FIXED = "SELECT 3, 1, * FROM (VALUES"
SINGLE_LINE = "item.section <> 1 AND"
EDITABLE = """
            SELECT 3, p.ord, 1, 'adequacy:' || (p.body ->> 'designator'),
                'Adequacy (' || (p.body ->> 'designator') || ')',
                ARRAY['cytology', 'parts', (p.ord - 1)::text, 'adequacy'], 2000, true
            FROM jsonb_array_elements(source #> '{cytology,parts}') WITH ORDINALITY p(body, ord)
            UNION ALL
            SELECT 4, 1, * FROM (VALUES"""
CORRECTION = "corrected := reports_revision_fields(frozen, target.id, head, false, NEW);"
ATTRIBUTION = """
    IF corrected ? 'cytology' THEN
        corrected := jsonb_set(corrected, '{cytology,parts}', (
            SELECT jsonb_agg(CASE WHEN head.amendment_values ? ('adequacy:' || (p.body ->> 'designator'))
                THEN p.body || jsonb_build_object(
                    'corrected_in', NEW.number,
                    'recorder', document #>> '{signature,signer,name}',
                    'recorded_at', to_char(NEW.signed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
                ) ELSE p.body END ORDER BY p.ord)
            FROM jsonb_array_elements(corrected #> '{cytology,parts}') WITH ORDINALITY p(body, ord)
        ), false);
    END IF;"""

if FIELDS.count(FIXED) != 1 or FIELDS.count(SINGLE_LINE) != 1 or SUPPLEMENTS.count(CORRECTION) != 1:
    raise RuntimeError("Expected one shared report field list and correction step.")
CORRECTIONS = FIELDS.replace(FIXED, EDITABLE).replace(SINGLE_LINE, "item.section NOT IN (1, 3) AND")
ISSUE = SUPPLEMENTS.replace(CORRECTION, CORRECTION + ATTRIBUTION)

DROP = """
DROP TRIGGER reports_cytology_amendment_author ON reports_amendmentrevision;
DROP FUNCTION reports_cytology_amendment_author();
DROP TRIGGER reports_cytology_open_work ON histology_sendback;
DROP TRIGGER reports_cytology_open_work ON signout_assignment;
DROP TRIGGER reports_cytology_open_work ON histology_slide;
DROP TRIGGER reports_cytology_open_work ON histology_block;
DROP FUNCTION reports_cytology_open_work();
DROP TRIGGER reports_reportversion_reviewed_cytology ON reports_reportversion;
DROP FUNCTION reports_reportversion_reviewed_cytology();
DROP FUNCTION reports_cytology_diagnoses(bigint);
DROP FUNCTION reports_cytology_parts(bigint);
DROP FUNCTION reports_cytology_projection(bigint);
DROP FUNCTION reports_cytology_recorded_at(bigint);
DROP FUNCTION reports_cytology_lock(bigint);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'cytology')
       OR EXISTS (SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) AS k
                  WHERE k LIKE 'adequacy:%') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0018 with a signed cytology review or correction.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0017_referral_summaries"),
        ("cytology", "0003_screening"),
        ("stain_runs", "0004_material_guards"),
    ]
    operations = [
        migrations.RunSQL(PROJECTION + RELEASE + CORRECTIONS + ISSUE, SUPPLEMENTS + FIELDS + DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
