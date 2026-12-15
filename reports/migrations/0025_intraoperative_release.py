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

DROP = """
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
        migrations.RunSQL(PROJECTION + RELEASE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, PROTECT),
    ]
