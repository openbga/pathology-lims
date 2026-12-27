"""The database rules of a clinical case's report (reports.clinical_release).

Its original gives exactly the reviewed results of the case, built here from the same rows, and is
signed by a pathologist with sign-out permission once every specimen that is not rejected had a
test ordered on it, a test stands, every test that stands has its latest result reviewed and no
requisition hold is open. No other case's report has the section. Later versions carry it as signed
(reports_reportversion_supplements). Once the report is signed, no order, result or review of the
case is written and no specimen changes its type. A specimen can be recorded without a site, so a
correction may clear a printed one. Unapplying is refused while such a report is signed.
"""

from importlib import import_module

from django.db import migrations

REMOTE = import_module("reports.migrations.0026_remote_sites")

PROJECTION = """
-- What the latest result of an order says, field by field in the ordered test's order, as the
-- case's page words it. Null when that result is not reviewed.
CREATE FUNCTION reports_clinical_fields(placed bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_agg(jsonb_build_object(
        'name', f.line -> 'name',
        'value', CASE v.comparator WHEN '<' THEN 'Less than ' WHEN '>' THEN 'More than ' ELSE '' END
            || CASE WHEN coalesce(v.bound, v.number) IS NULL THEN v.text
                ELSE round(coalesce(v.bound, v.number), (f.line ->> 'decimals')::integer)::text END,
        'unit', CASE WHEN coalesce(v.bound, v.number) IS NULL THEN ''
            ELSE coalesce(f.line #>> '{unit,symbol}', '') END,
        'not_given', v.not_given
    ) ORDER BY f.ord)
    FROM (SELECT id FROM clinical_clinicalresult WHERE order_id = placed
          ORDER BY sequence DESC LIMIT 1) latest
    JOIN clinical_clinicalresultreview w ON w.result_id = latest.id
    CROSS JOIN LATERAL jsonb_array_elements(clinical_result_fields(latest.id))
        WITH ORDINALITY f(line, ord)
    JOIN clinical_clinicalresultvalue v
        ON v.result_id = latest.id AND v.field_id = (f.line ->> 'id')::bigint;
$$;

CREATE FUNCTION reports_clinical_projection(subject bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object('format', 'pl.clinical-results/1', 'specimens',
        jsonb_agg(jsonb_build_object(
            'designator', p.designator, 'specimen_type', t.name,
            'rejected', j.part_id IS NOT NULL, 'tests', coalesce(orders.tests, '[]'::jsonb)
        ) ORDER BY p.sequence))
    FROM cases_part p
    LEFT JOIN cases_clinicalspecimen s ON s.part_id = p.id
    LEFT JOIN catalog_specimentype t ON t.id = s.specimen_type_id
    LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object(
            'code', v.data #> '{test,code}', 'name', v.data #> '{test,name}',
            'fields', coalesce(reports_clinical_fields(o.id), '[]'::jsonb)
        ) ORDER BY o.id) AS tests
        FROM clinical_clinicalorder o JOIN catalog_clinicaltestversion v ON v.id = o.test_version_id
        WHERE o.part_id = p.id AND o.cancelled_at IS NULL AND j.part_id IS NULL
    ) orders ON true
    WHERE p.case_id = subject;
$$;

CREATE FUNCTION reports_clinical_complete(subject bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    WITH remaining AS (
        SELECT p.id FROM cases_part p WHERE p.case_id = subject
            AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
    ), standing AS (
        SELECT o.id FROM clinical_clinicalorder o JOIN remaining r ON r.id = o.part_id
        WHERE o.cancelled_at IS NULL
    )
    SELECT EXISTS (SELECT FROM standing)
        AND NOT EXISTS (SELECT FROM standing WHERE reports_clinical_fields(id) IS NULL)
        AND NOT EXISTS (SELECT FROM remaining r WHERE NOT EXISTS (
            SELECT FROM clinical_clinicalorder o WHERE o.part_id = r.id));
$$;

CREATE FUNCTION reports_clinical_recorded_at(subject bigint)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT max(greatest(o.ordered_at, o.cancelled_at, r.recorded_at, w.reviewed_at))
    FROM cases_part p JOIN clinical_clinicalorder o ON o.part_id = p.id
    LEFT JOIN clinical_clinicalresult r ON r.order_id = o.id
    LEFT JOIN clinical_clinicalresultreview w ON w.result_id = r.id
    WHERE p.case_id = subject;
$$;
"""

RULES = """
-- Fires after reports_reportversion_follows_history, which holds the case at READ COMMITTED, and
-- reports_reportversion_log_agrees, which refuses duplicate JSON keys.
CREATE FUNCTION reports_reportversion_reviewed_clinical() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    document jsonb := NEW.content::jsonb;
BEGIN
    SELECT r.case_id INTO subject FROM reports_report r JOIN cases_case c ON c.id = r.case_id
        JOIN catalog_casetype t ON t.id = c.case_type_id
        WHERE r.id = NEW.report_id AND t.kind = 'clinical';
    IF NOT FOUND THEN
        IF document ? 'clinical' THEN
            RAISE EXCEPTION 'Only the report of a clinical case includes clinical results.'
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
    -- Later issues carry the signed section: reports_reportversion_supplements compares it.
    IF NEW.kind <> 'original' THEN
        RETURN NEW;
    END IF;
    IF NOT stain_runs_open_case(subject) OR NOT reports_clinical_complete(subject)
       OR EXISTS (SELECT FROM requisitions_deficiency d WHERE d.case_id = subject AND d.holding
                  AND NOT EXISTS (SELECT FROM requisitions_decision WHERE deficiency_id = d.id))
       OR NEW.signed_at < reports_clinical_recorded_at(subject) THEN
        RAISE EXCEPTION 'Review every result and resolve every hold before signing.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF document -> 'clinical' IS DISTINCT FROM reports_clinical_projection(subject)
       OR document -> 'parts' IS DISTINCT FROM reports_cytology_parts(subject)
       OR document -> 'diagnoses' IS DISTINCT FROM '[]'::jsonb
       OR (document - ARRAY['format','version','signature','laboratory','case','patient',
                            'client','clinician','parts','diagnoses','clinical','call_log',
                            'remote_reviews']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Include exactly the reviewed results of the case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_reportversion_reviewed_clinical BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_reviewed_clinical();

-- A sign-out holds the case row until it commits: wait for it, then read what it committed.
CREATE FUNCTION reports_signed_out_keeps_results() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    part bigint;
BEGIN
    IF TG_TABLE_NAME = 'clinical_clinicalresult' THEN
        SELECT part_id INTO part FROM clinical_clinicalorder WHERE id = NEW.order_id;
    ELSIF TG_TABLE_NAME = 'clinical_clinicalresultreview' THEN
        SELECT o.part_id INTO part FROM clinical_clinicalresult r
            JOIN clinical_clinicalorder o ON o.id = r.order_id WHERE r.id = NEW.result_id;
    ELSE
        part := NEW.part_id;
    END IF;
    PERFORM clinical_hold_case(part);
    IF EXISTS (
        SELECT FROM cases_part p JOIN reports_report r ON r.case_id = p.case_id
        JOIN reports_reportversion v ON v.report_id = r.id WHERE p.id = part
    ) THEN
        RAISE EXCEPTION 'The tests and results of a signed clinical case are kept as signed.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_signed_out_keeps_results BEFORE INSERT OR UPDATE ON clinical_clinicalorder
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_results();
CREATE TRIGGER reports_signed_out_keeps_results BEFORE INSERT ON clinical_clinicalresult
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_results();
CREATE TRIGGER reports_signed_out_keeps_results BEFORE INSERT ON clinical_clinicalresultreview
    FOR EACH ROW EXECUTE FUNCTION reports_signed_out_keeps_results();
CREATE TRIGGER reports_signed_out_keeps_results
    BEFORE UPDATE OF specimen_type_id ON cases_clinicalspecimen
    FOR EACH ROW WHEN (NEW.specimen_type_id IS DISTINCT FROM OLD.specimen_type_id)
    EXECUTE FUNCTION reports_signed_out_keeps_results();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'clinical') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0028 with a signed clinical report.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER reports_signed_out_keeps_results ON cases_clinicalspecimen;
DROP TRIGGER reports_signed_out_keeps_results ON clinical_clinicalresultreview;
DROP TRIGGER reports_signed_out_keeps_results ON clinical_clinicalresult;
DROP TRIGGER reports_signed_out_keeps_results ON clinical_clinicalorder;
DROP FUNCTION reports_signed_out_keeps_results();
DROP TRIGGER reports_reportversion_reviewed_clinical ON reports_reportversion;
DROP FUNCTION reports_reportversion_reviewed_clinical();
DROP FUNCTION reports_clinical_recorded_at(bigint);
DROP FUNCTION reports_clinical_complete(bigint);
DROP FUNCTION reports_clinical_projection(bigint);
DROP FUNCTION reports_clinical_fields(bigint);
"""

# reports.0024 allows a consultation's printed site to be cleared; a clinical specimen's too.
SITE = (
    "reports_corrected_fields",
    "NOT (source ? 'consultation')",
    "NOT (source ?| ARRAY['consultation', 'clinical'])",
)


def allow_blank_site(apps, schema_editor):
    REMOTE._rewrite(schema_editor, [SITE])


def require_site(apps, schema_editor):
    name, old, new = SITE
    REMOTE._rewrite(schema_editor, [(name, new, old)])


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0027_section_codes"),
        ("clinical", "0008_limit_and_reason_rules"),
    ]

    operations = [
        migrations.RunPython(allow_blank_site, require_site),
        migrations.RunSQL(PROJECTION + RULES, DROP),
    ]
