"""Correct a result of a signed clinical case in an amendment (reports.clinical_fields).

A result that corrects another, and its review, are recorded after the report is signed too. An
amendment names the reviewed result it prints: the latest of its order, saying something other than
the report it corrects. The database builds the test's new lines from that result and adds the
lines they replace to the test's corrections. Everything else about a signed case's tests stays as
signed (0028).

Unapplying is refused once a result was corrected after its report was signed.
"""

from importlib import import_module

from django.db import migrations

REMOTE = import_module("reports.migrations.0026_remote_sites")

RULES = """
-- Every test a clinical report gives, in its order. A specimen has one standing order of a test,
-- and a test's code never changes, so a letter and a code name one of them.
CREATE FUNCTION reports_clinical_tests(source jsonb)
RETURNS TABLE (ord bigint, selector text, label text, path text[])
LANGUAGE sql IMMUTABLE AS $$
    SELECT row_number() OVER (ORDER BY s.ord, t.ord),
        'clinical:' || (s.body ->> 'designator') || ':' || (t.body ->> 'code'),
        'Result of ' || (t.body ->> 'name') || ' (specimen ' || (s.body ->> 'designator') || ')',
        ARRAY['clinical', 'specimens', (s.ord - 1)::text, 'tests', (t.ord - 1)::text]
    FROM jsonb_array_elements(source #> '{clinical,specimens}') WITH ORDINALITY s(body, ord)
    CROSS JOIN LATERAL jsonb_array_elements(s.body -> 'tests') WITH ORDINALITY t(body, ord);
$$;

-- The test at `item` as the chosen result corrects it, with the lines it replaces added to its
-- corrections. Null unless that
-- result is the latest of the test's order, is reviewed and says something else.
CREATE FUNCTION reports_clinical_correction(source jsonb, item text[], chosen text)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT signed.test || jsonb_build_object(
        'fields', said.fields,
        'corrections', coalesce(signed.test -> 'corrections', '[]'::jsonb)
            || jsonb_build_array(jsonb_build_object('replaced', signed.test -> 'fields'))
    )
    FROM (
        SELECT source #> item AS test, source #>> (item[1:3] || 'designator'::text) AS letter
    ) signed
    JOIN clinical_clinicalresult r ON r.id = chosen::bigint AND r.id::text = chosen
    JOIN clinical_clinicalorder o ON o.id = r.order_id AND o.cancelled_at IS NULL
    JOIN catalog_clinicaltestversion v
        ON v.id = o.test_version_id AND v.data #>> '{test,code}' = signed.test ->> 'code'
    JOIN cases_part p ON p.id = o.part_id AND p.designator = signed.letter
    JOIN cases_case c ON c.id = p.case_id AND c.number = source #>> '{case,number}'
    CROSS JOIN LATERAL (SELECT reports_clinical_fields(o.id) AS fields) said
    WHERE said.fields <> signed.test -> 'fields' AND NOT EXISTS (
        SELECT FROM clinical_clinicalresult l WHERE l.order_id = o.id AND l.sequence > r.sequence
    );
$$;

-- After reports_amendment_revision_valid, which holds the case and checks each chosen result.
CREATE FUNCTION reports_clinical_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM jsonb_object_keys(NEW.amendment_values) k WHERE k LIKE 'clinical:%')
       AND (NOT further_work_staff(NEW.saved_by_id, false, true) OR EXISTS (
            SELECT FROM jsonb_each_text(NEW.amendment_values) kv
            JOIN clinical_clinicalresultreview w ON w.result_id = CASE
                WHEN kv.key LIKE 'clinical:%' THEN kv.value::bigint END
            WHERE w.reviewed_at > NEW.saved_at
       )) THEN
        RAISE EXCEPTION 'A pathologist with sign-out permission chooses a result after its review.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_clinical_revision BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_clinical_revision();
"""

GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision, clinical_clinicalresult
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) k
               WHERE k LIKE 'clinical:%')
       OR EXISTS (
            SELECT FROM clinical_clinicalresult r
            JOIN clinical_clinicalorder o ON o.id = r.order_id
            JOIN cases_part p ON p.id = o.part_id
            JOIN reports_report d ON d.case_id = p.case_id
            JOIN reports_reportversion v ON v.report_id = d.id AND v.kind = 'original'
            WHERE r.recorded_at > v.signed_at
       ) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0029 with a corrected signed result.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

DROP = """
DROP TRIGGER reports_clinical_revision ON reports_amendmentrevision;
DROP FUNCTION reports_clinical_revision();
DROP FUNCTION reports_clinical_correction(jsonb, text[], text);
DROP FUNCTION reports_clinical_tests(jsonb);
"""

FINDINGS = """            SELECT 0, ord, 1, selector, label, path, 19, true
            FROM reports_gynecology_fields(source)
"""
SELECTION = "        IF item.section = 0 THEN\n"
ADEQUACY = "    IF corrected ? 'cytology' THEN\n"
REVIEWED = "    PERFORM clinical_hold_case(part);\n"

CHANGES = [
    # The results come first among the fields an amendment can correct.
    (
        "reports_corrected_fields",
        FINDINGS,
        FINDINGS
        + """            UNION ALL
            SELECT -1, ord, 1, selector, label, path, 19, true
            FROM reports_clinical_tests(source)
""",
    ),
    (
        "reports_corrected_fields",
        SELECTION,
        """        IF item.section = -1 THEN
            replacement := reports_clinical_correction(source, item.path, entered);
            IF replacement IS NULL THEN
                RAISE EXCEPTION 'Choose the latest reviewed result of this test.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
            END IF;
        ELSIF item.section = 0 THEN
""",
    ),
    # Each correction this version makes, the last of its test, names the version.
    (
        "reports_reportversion_supplements",
        ADEQUACY,
        """    IF corrected ? 'clinical' THEN
        DECLARE
            item record;
        BEGIN
            FOR item IN SELECT path FROM reports_clinical_tests(corrected)
                        WHERE head.amendment_values ? selector LOOP
                corrected := jsonb_set(corrected, item.path || '{corrections,-1,corrected_in}',
                                       to_jsonb(NEW.number));
            END LOOP;
        END;
    END IF;
"""
        + ADEQUACY,
    ),
    # Every test of a signed report has a reviewed result, so a later result corrects one.
    (
        "reports_signed_out_keeps_results",
        REVIEWED,
        REVIEWED
        + """    IF TG_TABLE_NAME = 'clinical_clinicalresult' THEN
        IF NEW.sequence > 1 THEN RETURN NEW; END IF;
    ELSIF TG_TABLE_NAME = 'clinical_clinicalresultreview' THEN
        IF (SELECT r.sequence > 1 FROM clinical_clinicalresult r WHERE r.id = NEW.result_id) THEN
            RETURN NEW;
        END IF;
    END IF;
""",
    ),
]


def allow_corrections(apps, schema_editor):
    REMOTE._rewrite(schema_editor, CHANGES)


def refuse_corrections(apps, schema_editor):
    REMOTE._rewrite(schema_editor, [(name, new, old) for name, old, new in reversed(CHANGES)])


class Migration(migrations.Migration):
    dependencies = [("reports", "0028_clinical_release")]

    operations = [
        migrations.RunSQL(RULES, DROP),
        migrations.RunPython(allow_corrections, refuse_corrections),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
