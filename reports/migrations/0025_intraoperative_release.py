"""Issue current intraoperative reviews and retain the signed source on later versions."""

from importlib import import_module

from django.db import migrations

PROTECT = import_module("intraoperative.migrations.0001_initial").PROTECT
INSTANT = import_module("reports.migrations.0013_report_call_log").INSTANT

PROJECTION = (
    """
-- The recorded public name is separate from the login fallback kept on the staff ledger.
CREATE FUNCTION reports_intraoperative_name(shown text, named boolean)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN named AND position('@' IN shown) = 0 THEN shown ELSE 'Laboratory staff member' END;
$$;

-- The service converts the three instants to local times for review. The
-- release trigger compares absolute instants, as for the optional call log.
CREATE FUNCTION reports_intraoperative_projection(subject bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object('format', 'pl.intraoperative/1', 'entries',
        jsonb_agg(jsonb_build_object(
            'number', e.number, 'designator', p.designator, 'kind', r.kind,
            'materials', coalesce(roster.items, '[]'::jsonb),
            'received_at', r.received_at, 'reported_at', x.occurred_at,
            'call_sequence', x.sequence,
            'speaker_name', reports_intraoperative_name(x.speaker_name, x.speaker_has_name),
            'preliminary', t.preliminary, 'deferred', t.deferred,
            'outcome', h.outcome, 'reviewed_at', h.recorded_at,
            'reviewer', reports_intraoperative_name(h.recorded_by_name, h.recorded_by_has_name)
        ) ORDER BY e.number))
    FROM intraoperative_entry e
    JOIN cases_part p ON p.id = e.part_id
    LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
    JOIN intraoperative_correlation h ON h.entry_id = e.id
    JOIN intraoperative_receipt r ON r.id = h.receipt_id
    JOIN intraoperative_result t ON t.id = h.result_id
    JOIN reports_callentry x ON x.id = t.call_id
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object(
            'identifier', p.designator || coalesce(b.number::text, parent.number::text, '')
                || CASE WHEN s.id IS NULL THEN '' ELSE '-' || s.number END,
            'status', CASE WHEN j.part_id IS NOT NULL THEN 'Part rejected'
                WHEN s.rejected_at IS NOT NULL THEN 'Rejected'
                WHEN b.withdrawn_at IS NOT NULL THEN 'Withdrawn' ELSE 'Active' END
        ) ORDER BY coalesce(b.number, parent.number), s.number NULLS FIRST) AS items
        FROM intraoperative_material m
        LEFT JOIN histology_block b ON b.id = m.block_id
        LEFT JOIN histology_slide s ON s.id = m.slide_id
        LEFT JOIN histology_block parent ON parent.id = s.block_id
        WHERE m.result_id = t.id
    ) roster ON true
    WHERE e.case_id = subject AND NOT r.voided AND intraoperative_current(e.id)
      AND NOT EXISTS (SELECT FROM intraoperative_correlation n WHERE n.supersedes_id = h.id)
    HAVING count(*) > 0;
$$;

CREATE FUNCTION reports_intraoperative_instant(shown text)
RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
DECLARE
"""
    + INSTANT
    + """
BEGIN
    IF shown ~ instant_form AND left(shown, 26) = to_char(
        left(shown, 26)::timestamp, 'YYYY-MM-DD"T"HH24:MI:SS.US'
    ) THEN RETURN shown::timestamptz; END IF;
    RAISE EXCEPTION 'Keep the measured consultation time and its offset.'
        USING ERRCODE = 'check_violation';
END;
$$;

CREATE FUNCTION reports_intraoperative_instants(section jsonb)
RETURNS jsonb LANGUAGE sql STABLE STRICT AS $$
    SELECT jsonb_set(section, '{entries}', coalesce(jsonb_agg(item || jsonb_build_object(
        'received_at', reports_intraoperative_instant(item ->> 'received_at'),
        'reported_at', reports_intraoperative_instant(item ->> 'reported_at'),
        'reviewed_at', reports_intraoperative_instant(item ->> 'reviewed_at')
    ) ORDER BY ord), '[]'::jsonb), false)
    FROM jsonb_array_elements(section -> 'entries') WITH ORDINALITY entry(item, ord);
$$;
"""
)

RELEASE = """
-- The history trigger already holds the case at READ COMMITTED. Entries
-- appended by a concurrent writer are now visible. The log rule has checked
-- unique JSON keys. Other workflows cannot acquire this optional section.
CREATE FUNCTION reports_reportversion_reviewed_intraoperative() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    document jsonb := NEW.content::jsonb;
    original json := NEW.content::json;
    copied json := coalesce(original #> '{addition,original}', original #> '{amendment,preserved}');
BEGIN
    SELECT r.case_id INTO subject FROM reports_report r WHERE r.id = NEW.report_id
        AND EXISTS (SELECT FROM intraoperative_entry WHERE case_id = r.case_id);
    IF NOT FOUND THEN
        IF document ? 'intraoperative' THEN
            RAISE EXCEPTION 'Only a case with intraoperative consultations can include this section.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    IF NOT pg_try_advisory_xact_lock_shared(19553, (NEW.signed_by_id % 2147483647)::integer)
       OR NOT further_work_staff(NEW.signed_by_id, false, true)
       OR NOT reports_call_staff(NEW.signed_by_id, document #>> '{signature,signer,name}',
                                 ARRAY['pathologist']) THEN
        RAISE EXCEPTION 'Check the signing pathologist and current sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- jsonb equality alone accepts fractional or exponential number tokens.
    IF (original #> '{signature,signer,id}')::text IS DISTINCT FROM NEW.signed_by_id::text
       OR (original #> '{version,sequence}')::text IS DISTINCT FROM NEW.sequence::text
       OR (copied #> '{version,sequence}')::text !~ '^[1-9][0-9]*$'
       OR (copied #> '{signature,signer,id}')::text !~ '^(0|-?[1-9][0-9]*)$'
       OR EXISTS (
           SELECT FROM json_array_elements(original #> '{intraoperative,entries}') item
           WHERE (item -> 'number')::text ~ '^[1-9][0-9]*$' IS NOT TRUE
              OR (item -> 'call_sequence')::text ~ '^[1-9][0-9]*$' IS NOT TRUE
       ) THEN
        RAISE EXCEPTION 'Keep exact consultation, communication and report numbers.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- Supplements compare with the signed shared source. Current work and
    -- subsequent changes to the staff ledger cannot rewrite earlier facts.
    IF NEW.kind <> 'original' THEN RETURN NEW; END IF;
    PERFORM reports_consultation_lock(subject);
    IF NOT stain_runs_open_case(subject) OR NOT further_work_ready(subject)
       OR further_work_open(subject) OR intraoperative_hold(subject, NULL)
       OR NOT intraoperative_ready(subject, NEW.signed_by_id)
       OR NEW.signed_at < greatest(intraoperative_recorded_at(subject),
                                   reports_consultation_recorded_at(subject))
       OR NEW.signed_by_id IS DISTINCT FROM (
           SELECT pathologist_id FROM signout_assignment WHERE case_id = subject
           ORDER BY sequence DESC LIMIT 1
       ) OR EXISTS (
           SELECT FROM cases_part p WHERE p.case_id = subject
           AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
           AND intraoperative_draft(p.id) IS NULL
       ) THEN
        RAISE EXCEPTION 'Review every current consultation, assignment and remaining diagnosis.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF reports_intraoperative_instants(document -> 'intraoperative')
            IS DISTINCT FROM reports_intraoperative_projection(subject)
       OR document -> 'parts' IS DISTINCT FROM reports_cytology_parts(subject)
       OR document -> 'diagnoses' IS DISTINCT FROM reports_cytology_diagnoses(subject)
       OR document -> 'signature' IS DISTINCT FROM jsonb_build_object(
           'meaning', 'Signed out', 'signed_at', document #> '{signature,signed_at}',
           'signer', jsonb_build_object('id', NEW.signed_by_id,
                                       'name', document #>> '{signature,signer,name}')
       ) OR (document - ARRAY['format','version','signature','laboratory','case','patient',
                               'client','clinician','parts','diagnoses','intraoperative','markers',
                               'call_log']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Issue exactly the current intraoperative reviews and local findings.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Check the reviewed intraoperative section.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_reportversion_reviewed_intraoperative BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_reviewed_intraoperative();

-- After the application and ordinary draft guards have taken their locks,
-- a direct writer must also have the current grant. Never wait for an
-- earlier account gate while holding the case.
CREATE FUNCTION reports_intraoperative_amendment_author() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        JOIN intraoperative_entry e ON e.case_id = r.case_id WHERE v.id = NEW.source_id
    ) AND (NOT pg_try_advisory_xact_lock_shared(19553, (NEW.saved_by_id % 2147483647)::integer)
           OR NOT further_work_staff(NEW.saved_by_id, false, true)) THEN
        RAISE EXCEPTION 'Saving this amendment requires a pathologist with sign-out permission.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_intraoperative_amendment_author BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_intraoperative_amendment_author();

CREATE FUNCTION reports_intraoperative_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM intraoperative_entry WHERE case_id = NEW.case_id) THEN
        PERFORM cases_require_read_committed();
        PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
        IF NOT stain_runs_open_case(NEW.case_id)
           OR NOT further_work_staff(NEW.pathologist_id, false, false) THEN
            RAISE EXCEPTION 'Assign an open case to an active pathologist.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_intraoperative_assignment BEFORE INSERT ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION reports_intraoperative_assignment();
"""

AMENDMENTS = r"""
-- A previously selected professional or affiliation can have retired. Only
-- new selections need today's directory. Superseded or void conversations
-- cannot support another review, even for the same outcome.
CREATE FUNCTION reports_intraoperative_calls(subject bigint)
RETURNS TABLE(sequence integer, speaker_name text, occurred_at timestamptz,
              recorded_at timestamptz, available boolean)
LANGUAGE sql STABLE AS $$
    SELECT x.sequence, x.speaker_name::text, x.occurred_at, x.recorded_at,
           further_work_staff(x.speaker_id, false, false) AND a.is_active AND p.is_active
             AND a.clinician_id = x.clinician_id AND a.client_id = x.client_id
             AND (a.site_id IS NULL OR a.site_id = x.site_id)
    FROM reports_printable_calls(subject) x
    JOIN clients_clinicianaffiliation a ON a.id = x.affiliation_id
    JOIN clients_clinician p ON p.id = x.clinician_id
    WHERE x.recipient_site_id IS NULL OR x.recipient_site_id = x.site_id;
$$;

-- Derive the exact changed rows from the shared source after the marker
-- and referral checks. The same checks run at save and issue. The normal
-- field list below still rejects any unknown or unchanged selections.
CREATE FUNCTION reports_intraoperative_fields(
    source jsonb, target_key bigint, proposal reports_amendmentrevision, saving boolean,
    issue reports_reportversion
) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    section jsonb := source -> 'intraoperative';
    item record;
    field record;
    row_data jsonb;
    selected record;
    participant bigint;
    renew boolean;
    diagnosed boolean;
    prefix text;
    selector text;
    entered text;
    instant text;
    labels text[] := ARRAY[]::text[];
    tail integer;
    corrected jsonb;
BEGIN
    IF section IS NULL THEN
        RETURN reports_non_marker_fields(source, target_key, proposal, saving);
    END IF;
    SELECT r.case_id INTO subject FROM reports_report r
        JOIN reports_reportversion v ON v.report_id = r.id WHERE v.id = target_key;
    FOR item IN
        SELECT body, ord FROM jsonb_array_elements(section -> 'entries')
            WITH ORDINALITY e(body, ord) ORDER BY ord
    LOOP
        row_data := item.body;
        prefix := 'intraoperative:' || (row_data ->> 'number') || ':';
        SELECT count(*) > 0, coalesce(bool_or(
            proposal.amendment_values ? ('diagnosis:' || letters)
            OR proposal.amendment_values ? ('comment:' || letters)
        ), false) INTO diagnosed, renew
        FROM jsonb_array_elements(source -> 'diagnoses') d
        CROSS JOIN LATERAL (
            SELECT string_agg(letter, ',' ORDER BY pos) AS letters
            FROM jsonb_array_elements_text(d -> 'parts') WITH ORDINALITY p(letter, pos)
        ) g WHERE (d -> 'parts') ? (row_data ->> 'designator');
        FOR field IN
            SELECT * FROM (VALUES
                (1, 'preliminary', 'Preliminary diagnosis'), (2, 'deferred', 'Preliminary deferral'),
                (3, 'call', 'Communication'), (4, 'outcome', 'Correlation')
            ) AS fields(pos, leaf, title) ORDER BY pos
        LOOP
            selector := prefix || field.leaf;
            CONTINUE WHEN NOT proposal.amendment_values ? selector;
            entered := proposal.amendment_values ->> selector;
            IF jsonb_typeof(proposal.amendment_values -> selector) IS DISTINCT FROM 'string'
               OR normalize(entered, NFKC) !~ '\S' OR normalize(entered, NFKC) ~ '^\s|\s$'
               OR entered ~ E'\r' THEN
                RAISE EXCEPTION 'Use valid consultation wording and choices.'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF field.leaf = 'preliminary' THEN
                IF length(entered) > 4000 OR entered = row_data ->> 'preliminary' THEN
                    RAISE EXCEPTION 'Enter a changed preliminary diagnosis.'
                        USING ERRCODE = 'check_violation';
                END IF;
                row_data := jsonb_set(row_data, '{preliminary}', to_jsonb(entered), false);
            ELSIF field.leaf = 'deferred' THEN
                IF entered NOT IN ('yes', 'no') OR (entered = 'yes') = (row_data ->> 'deferred')::boolean
                   OR (row_data ->> 'kind' <> 'gross' AND row_data -> 'materials' = '[]'::jsonb) THEN
                    RAISE EXCEPTION 'Keep the recorded material for a change to deferral.'
                        USING ERRCODE = 'check_violation';
                END IF;
                row_data := jsonb_set(row_data, '{deferred}', to_jsonb(entered = 'yes'), false);
            ELSIF field.leaf = 'call' THEN
                -- The service already holds the parties ahead of Case. Refuse
                -- direct writers instead of waiting for locks in reverse order.
                SELECT x.speaker_id INTO participant FROM reports_callentry x
                JOIN clients_clinicianaffiliation a ON a.id = x.affiliation_id
                JOIN clients_clinician p ON p.id = x.clinician_id
                WHERE x.case_id = subject AND x.sequence::text = entered FOR SHARE OF p, a NOWAIT;
                IF NOT FOUND OR entered = row_data ->> 'call_sequence'
                   OR NOT pg_try_advisory_xact_lock_shared(19553, (participant % 2147483647)::integer) THEN
                    RAISE EXCEPTION 'Check the selected communication and its participants.'
                        USING ERRCODE = 'check_violation';
                END IF;
                SELECT * INTO selected FROM reports_intraoperative_calls(subject)
                    WHERE sequence::text = entered AND available AND recorded_at <= proposal.saved_at
                      AND occurred_at >= (row_data ->> 'received_at')::timestamptz;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Choose a current communication after receipt on this case.'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF NOT saving THEN
                    instant := issue.content::jsonb #>> ARRAY[
                        'intraoperative', 'entries', (item.ord - 1)::text, 'reported_at'];
                    IF reports_intraoperative_instant(instant) IS DISTINCT FROM selected.occurred_at THEN
                        RAISE EXCEPTION 'Keep the time of the selected communication.'
                            USING ERRCODE = 'check_violation';
                    END IF;
                    row_data := row_data || jsonb_build_object('call_sequence', selected.sequence,
                        'speaker_name', selected.speaker_name, 'reported_at', instant);
                END IF;
            ELSE
                IF entered NOT IN ('agreement', 'deferred', 'minor', 'major')
                   OR (NOT diagnosed AND entered <> 'deferred')
                   OR (NOT renew AND entered = row_data ->> 'outcome')
                   OR (NOT proposal.amendment_values ? (prefix || 'call') AND NOT EXISTS (
                       SELECT FROM reports_intraoperative_calls(subject)
                       WHERE sequence::text = row_data ->> 'call_sequence'
                   )) THEN
                    RAISE EXCEPTION 'Review the current communication and covering diagnosis.'
                        USING ERRCODE = 'check_violation';
                END IF;
                row_data := jsonb_set(row_data, '{outcome}', to_jsonb(entered), false);
            END IF;
            renew := true;
            labels := array_append(labels, field.title || ' (consultation ' || (row_data ->> 'number')
                                   || ', part ' || (row_data ->> 'designator') || ')');
        END LOOP;
        CONTINUE WHEN NOT renew;
        IF NOT proposal.amendment_values ? (prefix || 'outcome') THEN
            RAISE EXCEPTION 'Choose a new correlation for every affected consultation.'
                USING ERRCODE = 'check_violation';
        END IF;
        proposal.amendment_values := proposal.amendment_values - ARRAY[
            prefix || 'preliminary', prefix || 'deferred', prefix || 'call', prefix || 'outcome'];
        IF NOT saving THEN
            -- Rebuild this correction with the signature's exact offset and
            -- independently verify that the reading represents the issue instant.
            instant := issue.content::jsonb #>> '{signature,signed_at}';
            IF reports_intraoperative_instant(instant) IS DISTINCT FROM issue.signed_at THEN
                RAISE EXCEPTION 'Keep the signing time of the consultation correction.'
                    USING ERRCODE = 'check_violation';
            END IF;
            row_data := row_data || jsonb_build_object(
                'corrected_in', issue.number,
                'recorder', reports_intraoperative_name(
                    issue.content::jsonb #>> '{signature,signer,name}',
                    reports_call_staff(issue.signed_by_id, issue.content::jsonb #>> '{signature,signer,name}',
                                       ARRAY['pathologist'], true)
                ),
                'recorded_at', instant
            );
            section := jsonb_set(section, ARRAY['entries', (item.ord - 1)::text], row_data, false);
        END IF;
    END LOOP;
    tail := CASE WHEN proposal.changes ->> -1 = 'Printed call log' THEN -2 ELSE -1 END;
    FOR i IN REVERSE cardinality(labels)..1 LOOP
        IF proposal.changes -> tail IS DISTINCT FROM to_jsonb(labels[i]) THEN
            RAISE EXCEPTION 'List consultation changes in report order.'
                USING ERRCODE = 'check_violation';
        END IF;
        proposal.changes := proposal.changes - tail;
    END LOOP;
    IF cardinality(labels) > 0 AND proposal.changes = '[]'::jsonb
       AND proposal.amendment_values = '{}'::jsonb
       AND proposal.collection_zone IS NULL AND proposal.collection_instant IS NULL THEN
        corrected := source - ARRAY['version', 'signature', 'addition', 'amendment', 'call_log'];
    ELSE
        corrected := reports_non_marker_fields(source, target_key, proposal, saving);
    END IF;
    RETURN jsonb_set(corrected, '{intraoperative}', section, false);
EXCEPTION WHEN data_exception OR lock_not_available THEN
    RAISE EXCEPTION 'Check the consultation changes and the selected communication.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_intraoperative_fields';
END;
$$;
"""

# The marker checker was renamed in 0017. Keep its handling of both shared
# markers and preserved additions, extending just the call for ordinary fields.
MARKERS = import_module("reports.migrations.0015_marker_results").CORRECTIONS
START = "CREATE FUNCTION reports_revision_fields("
BEFORE = MARKERS[MARKERS.index(START) :].replace(
    START, "CREATE OR REPLACE FUNCTION reports_before_referral_fields(", 1
)
CHECK = "reports_non_marker_fields(source, target_key, proposal, saving)"
if BEFORE.count(CHECK) != 1:
    raise RuntimeError("Expected one ordinary amendment field check.")
AFTER = BEFORE.replace(
    CHECK, "reports_intraoperative_fields(source, target_key, proposal, saving, issue)"
)

DROP = """
DROP FUNCTION reports_intraoperative_fields(jsonb, bigint, reports_amendmentrevision, boolean, reports_reportversion);
DROP FUNCTION reports_intraoperative_calls(bigint);
DROP TRIGGER reports_intraoperative_assignment ON signout_assignment;
DROP FUNCTION reports_intraoperative_assignment();
DROP TRIGGER reports_intraoperative_amendment_author ON reports_amendmentrevision;
DROP FUNCTION reports_intraoperative_amendment_author();
DROP TRIGGER reports_reportversion_reviewed_intraoperative ON reports_reportversion;
DROP FUNCTION reports_reportversion_reviewed_intraoperative();
DROP FUNCTION reports_intraoperative_instants(jsonb);
DROP FUNCTION reports_intraoperative_instant(text);
DROP FUNCTION reports_intraoperative_projection(bigint);
DROP FUNCTION reports_intraoperative_name(text, boolean);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0024_consultation_amendment_site"),
        ("intraoperative", "0002_guards"),
    ]
    operations = [
        migrations.RunSQL(PROJECTION + RELEASE + AMENDMENTS + AFTER, BEFORE + DROP),
        migrations.RunSQL(migrations.RunSQL.noop, PROTECT),
    ]
