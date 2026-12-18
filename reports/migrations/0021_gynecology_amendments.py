"""Correct only laboratory choices on a verified gynecologic source.

Extend 0018's field list and attribution step. Marker, referral, call log,
identity, collection, replacement and signature checks still run in full.
"""

from importlib import import_module

from django.db import migrations

REVIEW = import_module("reports.migrations.0018_cytology_review")
RELEASE = import_module("reports.migrations.0020_gynecology_release")

CHOICES = """
-- Paths come only from the retained parts of the frozen shared report.
CREATE FUNCTION reports_gynecology_fields(source jsonb)
RETURNS TABLE (ord bigint, selector text, label text, path text[])
LANGUAGE sql IMMUTABLE AS $$
    SELECT 0::bigint, 'gynecology:interpretation', 'Interpretation',
        ARRAY['gynecology', 'interpretation'] WHERE source ? 'gynecology'
    UNION ALL
    SELECT p.ord, 'gynecology:adequacy:' || (p.body ->> 'designator'),
        'Adequacy (' || (p.body ->> 'designator') || ')',
        ARRAY['gynecology', 'parts', (p.ord - 1)::text, 'adequacy']
    FROM jsonb_array_elements(source #> '{gynecology,parts}') WITH ORDINALITY p(body, ord);
$$;

-- Worklists and report actions check a selected revision for finding keys.
-- The result carries only the boolean needed to check supervision.
CREATE FUNCTION reports_amendment_has_gynecology_findings(revision_id bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) k
        WHERE a.id = revision_id AND k LIKE 'gynecology:%'
    );
$$;

-- Like the service, lock selected parents in key order before the case.
-- Check currency in a fresh statement after any wait.
CREATE FUNCTION reports_gynecology_amendment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    proposal reports_amendmentrevision;
BEGIN
    IF TG_TABLE_NAME = 'reports_amendmentrevision' THEN
        proposal := NEW;
    ELSE
        SELECT * INTO proposal FROM reports_amendmentrevision WHERE id = NEW.amendment_revision_id;
        IF NOT FOUND THEN RETURN NEW; END IF;
    END IF;
    IF EXISTS (
        SELECT FROM jsonb_object_keys(proposal.amendment_values) k WHERE k LIKE 'gynecology:%'
    ) THEN
        PERFORM reports_require_read_committed(TG_NAME);
        PERFORM FROM catalog_gynecologychoice c WHERE c.id IN (
            SELECT r.choice_id FROM jsonb_each_text(proposal.amendment_values) kv
            JOIN catalog_gynecologychoicerevision r ON r.id = CASE
                WHEN kv.key LIKE 'gynecology:%' AND kv.value ~ '^[1-9][0-9]{0,18}$'
                THEN kv.value::bigint END
            WHERE r.created_at <= proposal.saved_at
        ) ORDER BY c.id FOR SHARE;
        IF EXISTS (
            SELECT FROM jsonb_each_text(proposal.amendment_values) kv
            WHERE kv.key LIKE 'gynecology:%' AND NOT EXISTS (
                SELECT FROM catalog_gynecologychoicerevision r
                JOIN catalog_gynecologychoice c ON c.id = r.choice_id
                WHERE r.id = kv.value::bigint AND r.id::text = kv.value
                  AND r.created_at <= proposal.saved_at
                  AND r.is_active AND c.is_active AND c.revision = r.sequence
            )
        ) THEN
            RAISE EXCEPTION 'Select a current gynecologic result before saving or signing.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Use exact gynecologic choice revisions.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_amendment_gynecology BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_amendment();
CREATE TRIGGER reports_amendment_gynecology BEFORE INSERT ON reports_reportversion
    FOR EACH ROW WHEN (NEW.kind = 'amendment') EXECUTE FUNCTION reports_gynecology_amendment();

-- Run after reports_amendment_revision_valid has locked the case and draft
-- and verified the source. Losing supervision also stops a writer from
-- silently discarding the previous revision's pending result correction.
CREATE FUNCTION reports_gynecology_revision_author() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        JOIN reports_gynecologyrelease g ON g.case_id = r.case_id WHERE v.id = NEW.source_id
    ) THEN
        IF NOT further_work_staff(NEW.saved_by_id, false, true) THEN
            RAISE EXCEPTION 'Saving this amendment requires a pathologist with sign-out permission.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF (EXISTS (SELECT FROM jsonb_object_keys(NEW.amendment_values) k WHERE k LIKE 'gynecology:%')
            OR EXISTS (
                SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) k
                WHERE a.draft_id = NEW.draft_id AND a.revision = NEW.revision - 1
                  AND k LIKE 'gynecology:%'
            )) AND NOT reports_gynecology_supervisor(NEW.saved_by_id) THEN
            RAISE EXCEPTION 'Correcting a gynecologic finding requires cytology supervision.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_revision_author BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_revision_author();
"""

# A generated diagnosis and its empty comment are never independent inputs.
DIAGNOSIS = "AS k(col, field, label)"
FINDINGS = """
            WHERE NOT (source ? 'gynecology')
            UNION ALL
            SELECT 0, ord, 1, selector, label, path, 19, true
            FROM reports_gynecology_fields(source)"""
COLLECTION = "IF item.selector = 'collected_time' THEN"
SELECTION = """
        IF item.section = 0 THEN
            SELECT reports_gynecology_choice(r.id) INTO replacement
            FROM catalog_gynecologychoicerevision r
            WHERE r.id = entered::bigint AND r.id::text = entered
              AND r.kind = split_part(item.selector, ':', 2);
            IF NOT FOUND OR (replacement - ARRAY['revision_id','sequence','allow_release'])
                = ((corrected #> item.path) - ARRAY['revision_id','sequence','allow_release',
                                                   'corrected_in','recorder','recorded_at']) THEN
                RAISE EXCEPTION 'Choose a different result from the correct list.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
            END IF;
        ELSIF item.selector = 'collected_time' THEN"""

ATTRIBUTION = """
    IF corrected ? 'gynecology' THEN
        DECLARE
            item record;
            stamp jsonb := jsonb_build_object(
                'corrected_in', NEW.number,
                'recorder', document #>> '{signature,signer,name}',
                'recorded_at', to_char(NEW.signed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
            );
        BEGIN
            FOR item IN SELECT path FROM reports_gynecology_fields(corrected)
                        WHERE head.amendment_values ? selector LOOP
                corrected := jsonb_set(corrected, item.path, (corrected #> item.path) || stamp, false);
            END LOOP;
            corrected := jsonb_set(corrected, '{diagnoses}',
                reports_gynecology_diagnoses(corrected -> 'gynecology'), false);
        END;
    END IF;"""

DERIVATIVE = """
-- Permit differences only at the named choices. The supplement trigger
-- independently reconstructs every value, stamp and diagnosis from the
-- author's checked draft. Addenda keep every choice exactly as signed.
CREATE OR REPLACE FUNCTION reports_gynecology_derivative(document jsonb, source jsonb)
RETURNS boolean LANGUAGE plpgsql STABLE AS $$
DECLARE
    item record;
BEGIN
    IF document -> 'gynecology' IS DISTINCT FROM source -> 'gynecology' THEN
        IF NOT (document ? 'amendment') OR NOT reports_gynecology_supervisor(
            (document #>> '{signature,signer,id}')::bigint
        ) THEN RETURN false; END IF;
        FOR item IN SELECT path FROM reports_gynecology_fields(source)
                    WHERE (document #> '{amendment,changes}') ? label LOOP
            source := jsonb_set(source, item.path, document #> item.path, false);
        END LOOP;
    END IF;
    RETURN document -> 'gynecology' = source -> 'gynecology'
       AND document -> 'diagnoses' = reports_gynecology_diagnoses(source -> 'gynecology');
END;
$$;
"""

if (
    REVIEW.CORRECTIONS.count(DIAGNOSIS) != 1
    or REVIEW.CORRECTIONS.count(COLLECTION) != 1
    or REVIEW.ISSUE.count(REVIEW.CORRECTION) != 1
):
    raise RuntimeError("Expected one report field list, value check and correction step.")

CORRECTIONS = REVIEW.CORRECTIONS.replace(DIAGNOSIS, DIAGNOSIS + FINDINGS).replace(
    COLLECTION, SELECTION
)
ISSUE = REVIEW.ISSUE.replace(REVIEW.CORRECTION, REVIEW.CORRECTION + ATTRIBUTION)

DROP = """
DROP TRIGGER reports_gynecology_revision_author ON reports_amendmentrevision;
DROP FUNCTION reports_gynecology_revision_author();
DROP TRIGGER reports_amendment_gynecology ON reports_reportversion;
DROP TRIGGER reports_amendment_gynecology ON reports_amendmentrevision;
DROP FUNCTION reports_gynecology_amendment();
DROP FUNCTION reports_gynecology_fields(jsonb);
DROP FUNCTION reports_amendment_has_gynecology_findings(bigint);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) k
               WHERE k LIKE 'gynecology:%') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0021 with gynecologic corrections.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("reports", "0020_gynecology_release")]
    operations = [
        migrations.RunSQL(
            CHOICES + CORRECTIONS + ISSUE + DERIVATIVE,
            RELEASE.DERIVATIVE + REVIEW.ISSUE + REVIEW.CORRECTIONS + DROP,
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
