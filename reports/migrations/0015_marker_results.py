"""Keep optional results in their own sections and verify every changed printed leaf.

The case lock serializes marker revisions, completion changes and signatures.
Earlier content stays byte-for-byte as issued. The non-marker correction rules
remain the frozen ones from 0013, including identity, collection and call logs.
"""

from importlib import import_module

from django.db import migrations

CALLS = import_module("reports.migrations.0013_report_call_log")

PROJECTION = r"""
CREATE FUNCTION reports_marker_section(rows jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN rows IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('markers', rows) END;
$$;

-- reports_reportversion_follows_history already holds the case at READ COMMITTED.
-- reports_reportversion_further also holds and checks the exact selected order.
CREATE FUNCTION reports_reportversion_markers() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    document json := NEW.content::json;
    section json;
    subject bigint;
    expected jsonb;
    actual jsonb;
BEGIN
    IF NEW.kind = 'original' OR NEW.further_completion_id IS NOT NULL THEN
        SELECT case_id INTO subject FROM reports_report WHERE id = NEW.report_id;
        expected := nullif(signout_marker_projection(subject, NEW.further_completion_id), '[]'::jsonb);
        IF NEW.signed_at < signout_marker_recorded_at(subject, NEW.further_completion_id) THEN
            RAISE EXCEPTION 'Sign after the last marker result change.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    IF NEW.kind IN ('original', 'addendum') THEN
        actual := CASE WHEN NEW.kind = 'original' THEN document::jsonb -> 'markers'
                       ELSE document::jsonb #> '{addition,markers}' END;
        IF actual IS DISTINCT FROM expected THEN
            RAISE EXCEPTION 'Include exactly the reviewed marker results for these outputs.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    -- jsonb equality accepts 1.0 and 1e0 for 1. Frozen revision numbers are
    -- integer tokens, even in a section copied intact from a previous issue.
    FOREACH section IN ARRAY ARRAY[
        document -> 'markers', document #> '{addition,markers}',
        document #> '{amendment,preserved,markers}', document #> '{amendment,markers}'
    ] LOOP
        CONTINUE WHEN section IS NULL;
        IF json_typeof(section) <> 'array' OR json_array_length(section) = 0
            OR EXISTS (
                SELECT FROM json_array_elements(section) AS item
                WHERE (item -> 'revision')::text !~ '^[1-9][0-9]*$'
                   OR (item #> '{choice,revision}')::text !~ '^[1-9][0-9]*$'
            ) THEN
            RAISE EXCEPTION 'Keep the exact marker revision numbers.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END LOOP;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Keep the marker results in their recorded form.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_reportversion_markers BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_markers();

-- Like the service, take the current choices in parent key order before
-- reports_amendment_revision_valid takes the category and case locks.
CREATE FUNCTION reports_amendment_choice_locks() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    PERFORM c.id FROM catalog_markerchoice c WHERE c.id IN (
        SELECT r.choice_id FROM jsonb_each_text(NEW.amendment_values) kv
        JOIN catalog_markerchoicerevision r ON r.id = CASE
            WHEN kv.key LIKE 'marker:%:choice' AND kv.value ~ '^[1-9][0-9]{0,18}$'
            THEN kv.value::bigint END
    ) ORDER BY c.id FOR SHARE;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Choose a result for an existing marker.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_amendment_choice_locks BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_amendment_choice_locks();
"""

CORRECTIONS = r"""
ALTER FUNCTION reports_revision_fields(jsonb, bigint, reports_amendmentrevision, boolean)
    RENAME TO reports_non_marker_fields;

CREATE FUNCTION reports_revision_fields(
    source jsonb, target_key bigint, proposal reports_amendmentrevision, saving boolean,
    issue reports_reportversion DEFAULT NULL
) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    target jsonb;
    additional jsonb;
    extra_corrections jsonb;
    shared_results jsonb := source -> 'markers';
    prior jsonb;
    candidate record;
    attribute record;
    marker jsonb;
    changed boolean;
    selector text;
    entered text;
    replacement jsonb;
    labels text[] := ARRAY[]::text[];
    corrected jsonb;
    log_selected boolean := proposal.changes -> -1 = '"Printed call log"'::jsonb;
BEGIN
    SELECT content::jsonb INTO target FROM reports_reportversion WHERE id = target_key;
    -- The target alone owns this addition, including any preceding correction.
    -- The original addition remains in preserved with its own signature.
    extra_corrections := target #> '{amendment,markers}';
    additional := coalesce(extra_corrections, target #> '{amendment,preserved,markers}',
                           target #> '{addition,markers}');
    IF saving THEN
        SELECT amendment_values INTO prior FROM reports_amendmentrevision
        WHERE draft_id = proposal.draft_id AND revision = proposal.revision - 1;
    END IF;
    FOR candidate IN
        SELECT false AS extra, body, ord FROM jsonb_array_elements(shared_results) WITH ORDINALITY r(body, ord)
        UNION ALL
        SELECT true, body, ord FROM jsonb_array_elements(additional) WITH ORDINALITY r(body, ord)
        ORDER BY extra, ord
    LOOP
        marker := candidate.body;
        changed := false;
        FOR attribute IN
            SELECT * FROM (VALUES
                (1, 'choice', 'Marker result'),
                (2, 'narrative', 'Marker text'),
                (3, 'intensity', 'Marker intensity'),
                (4, 'intensity_unit', 'Marker intensity unit'),
                (5, 'proportion', 'Marker proportion'),
                (6, 'proportion_unit', 'Marker proportion unit')
            ) AS fields(pos, leaf, title) ORDER BY pos
        LOOP
            selector := 'marker:' || (marker ->> 'output') || ':' || attribute.leaf;
            CONTINUE WHEN NOT proposal.amendment_values ? selector;
            entered := proposal.amendment_values ->> selector;
            IF jsonb_typeof(proposal.amendment_values -> selector) IS DISTINCT FROM 'string'
                OR entered ~ E'\r' OR normalize(entered, NFKC) ~ '^\s|\s$' THEN
                RAISE EXCEPTION 'Use valid text for each selected marker field.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
            END IF;
            replacement := to_jsonb(entered);
            IF attribute.leaf = 'choice' THEN
                IF entered = '' THEN
                    replacement := 'null'::jsonb;
                ELSE
                    -- A new choice must be current at save. A saved choice is
                    -- immutable and remains usable on its own output after retirement.
                    SELECT jsonb_build_object('code', r.code, 'name', r.name, 'revision', r.sequence)
                    INTO replacement FROM catalog_markerchoicerevision r
                    JOIN catalog_markerchoice c ON c.id = r.choice_id
                    WHERE r.id = entered::bigint AND r.id::text = entered
                        AND r.is_active AND r.created_at <= proposal.saved_at
                        AND (NOT saving OR prior ->> selector = entered
                             OR (c.is_active AND c.revision = r.sequence));
                    IF NOT FOUND THEN
                        RAISE EXCEPTION 'Choose an available result.'
                            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
                    END IF;
                END IF;
            END IF;
            IF marker -> attribute.leaf IS NULL OR marker -> attribute.leaf = replacement THEN
                RAISE EXCEPTION 'A selected marker field must change.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
            END IF;
            marker := jsonb_set(marker, ARRAY[attribute.leaf], replacement, false);
            changed := true;
            labels := array_append(labels, attribute.title || ' (' || (marker ->> 'output') || ')');
            proposal.amendment_values := proposal.amendment_values - selector;
        END LOOP;
        CONTINUE WHEN NOT changed;
        IF length(marker ->> 'narrative') > 4000
            OR ((marker -> 'choice') = 'null'::jsonb AND marker ->> 'narrative' = '')
            OR NOT signout_marker_quantity_valid(marker ->> 'intensity', marker ->> 'intensity_unit')
            OR NOT signout_marker_quantity_valid(marker ->> 'proportion', marker ->> 'proportion_unit')
        THEN
            RAISE EXCEPTION 'Check the marker wording and quantities.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        IF NOT saving THEN
            marker := marker || jsonb_build_object(
                'corrected_in', issue.number,
                'recorder', issue.content::jsonb #>> '{signature,signer,name}',
                'recorded_at', to_char(issue.signed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
            );
            IF candidate.extra THEN
                extra_corrections := jsonb_build_array(marker);
            ELSE
                shared_results := jsonb_set(shared_results, ARRAY[(candidate.ord-1)::text], marker, false);
            END IF;
        END IF;
    END LOOP;
    -- Changed marker leaves follow the shared details in document order and
    -- precede the optional printed log. The prior rules check the rest.
    IF log_selected THEN
        proposal.changes := proposal.changes - (-1);
    END IF;
    FOR i IN REVERSE cardinality(labels)..1 LOOP
        IF proposal.changes -> -1 IS DISTINCT FROM to_jsonb(labels[i]) THEN
            RAISE EXCEPTION 'List exactly the changed marker fields in document order.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        proposal.changes := proposal.changes - (-1);
    END LOOP;
    IF proposal.changes ? 'Printed call log' THEN
        RAISE EXCEPTION 'List the printed call log once, after the changed marker fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
    END IF;
    IF log_selected THEN
        proposal.changes := proposal.changes || '["Printed call log"]'::jsonb;
    END IF;
    IF cardinality(labels) > 0 AND proposal.changes = '[]'::jsonb
        AND proposal.amendment_values = '{}'::jsonb
        AND jsonb_typeof(source -> 'diagnoses') = 'array' AND jsonb_typeof(source -> 'parts') = 'array'
        AND proposal.collection_zone IS NULL AND proposal.collection_instant IS NULL THEN
        corrected := source - ARRAY['version', 'signature', 'addition', 'amendment', 'call_log'];
    ELSE
        corrected := reports_non_marker_fields(source, target_key, proposal, saving);
    END IF;
    IF extra_corrections IS NOT NULL THEN
        corrected := corrected || jsonb_build_object('amendment', reports_marker_section(extra_corrections));
    END IF;
    RETURN corrected || reports_marker_section(shared_results);
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Correct only existing marker fields with valid values.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
END;
$$;
"""

# Retain 0013's complete target, category, authority and shared field checks.
# The new marker trigger has already compared the selected completion's rows.
ISSUE = (
    CALLS.ISSUE.replace(
        "IF explanation IS NULL",
        """IF addition ? 'markers' THEN
            changes := array_append(changes, 'Marker results');
        END IF;
        IF explanation IS NULL""",
    )
    .replace(
        "'results', results, 'changes', changes\n            ) THEN",
        "'results', results, 'changes', changes\n            ) || reports_marker_section(addition -> 'markers') THEN",
    )
    .replace(
        "reports_revision_fields(frozen, target.id, head, false)",
        "reports_revision_fields(frozen, target.id, head, false, NEW)",
    )
    .replace(
        "'results', prior #> '{addition,results}'\n        );",
        "'results', prior #> '{addition,results}'\n        ) || reports_marker_section(prior #> '{addition,markers}');",
    )
    .replace(
        "'preserved', preserved\n        )",
        "'preserved', preserved\n        ) || reports_marker_section(corrected #> '{amendment,markers}')",
    )
    .replace("IS DISTINCT FROM corrected\n", "IS DISTINCT FROM (corrected - 'amendment')\n")
)

DROP = """
DROP TRIGGER reports_reportversion_markers ON reports_reportversion;
DROP TRIGGER reports_amendment_choice_locks ON reports_amendmentrevision;
DROP FUNCTION reports_reportversion_markers();
DROP FUNCTION reports_amendment_choice_locks();
DROP FUNCTION reports_revision_fields(jsonb, bigint, reports_amendmentrevision, boolean, reports_reportversion);
ALTER FUNCTION reports_non_marker_fields(jsonb, bigint, reports_amendmentrevision, boolean)
    RENAME TO reports_revision_fields;
DROP FUNCTION reports_marker_section(jsonb);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision, signout_markerresultrevision,
        core_auditevent IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM signout_markerresultrevision)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'signout.markerresultrevision')
       OR EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'markers'
                OR content::jsonb #> '{addition,markers}' IS NOT NULL
                OR content::jsonb #> '{amendment,markers}' IS NOT NULL
                OR content::jsonb #> '{amendment,preserved,markers}' IS NOT NULL)
       OR EXISTS (SELECT FROM reports_amendmentrevision a, jsonb_object_keys(a.amendment_values) AS k
                  WHERE k LIKE 'marker:%') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0015 with marker history or signed results.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0014_further_completion"),
        ("signout", "0007_marker_results"),
    ]
    operations = [
        migrations.RunSQL(
            PROJECTION + CORRECTIONS + CALLS.SAVE + ISSUE, CALLS.ISSUE + DROP + CALLS.SAVE
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
