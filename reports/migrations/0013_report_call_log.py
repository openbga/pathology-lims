"""Each issue signs its own call log. Never rebuild earlier documents or drafts.

Use the frozen 0010 rules for every shared field, including private collection
evidence. The saved selection to correct the log has a change label and no
replacement value. It is checked against the *target*, not the shared source.
"""

from importlib import import_module

from django.db import migrations

AMENDMENTS = import_module("reports.migrations.0010_amendment_rules")

# Use the same grammar and instant comparison as the signature and receipt.
INSTANT = next(
    line for line in AMENDMENTS.RELEASE.splitlines() if "instant_form constant text" in line
)

CALLS = f"""
-- Take the laboratory before the case, including for a writer outside the
-- signing services. The existing history and revision rules lock the case.
CREATE FUNCTION reports_hold_call_placement() RETURNS trigger AS $$
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    PERFORM 1 FROM core_lab WHERE id = 1 FOR SHARE;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_call_placement BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_hold_call_placement();
CREATE TRIGGER reports_amendment_call_placement BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW WHEN (NEW.changes ? 'Printed call log')
    EXECUTE FUNCTION reports_hold_call_placement();

-- At issue compare the complete section, in order. For a correction, compare
-- only the conversations. Moving a section or showing an instant in a
-- different offset does not change what was communicated.
CREATE FUNCTION reports_same_calls(report_key bigint, section jsonb, check_placement boolean)
RETURNS boolean AS $$
DECLARE
    case_key bigint;
    placement text;
    conversation record;
    entries jsonb := section -> 'entries';
    item jsonb;
    at_text text;
    position integer := 0;
{INSTANT}
BEGIN
    SELECT call_log_placement INTO placement FROM core_lab WHERE id = 1;
    IF placement IS NULL OR placement = 'off' THEN
        RETURN section IS NULL;
    END IF;
    SELECT case_id INTO case_key FROM reports_report WHERE id = report_key;
    FOR conversation IN
        SELECT occurred_at, method, speaker_name, recipient_name, message, read_back
        FROM reports_printable_calls(case_key) ORDER BY occurred_at, first_sequence
    LOOP
        item := entries -> position;
        at_text := item ->> 'occurred_at';
        IF at_text IS NULL OR at_text !~ instant_form
            OR at_text::timestamptz IS DISTINCT FROM conversation.occurred_at
            OR item IS DISTINCT FROM jsonb_build_object(
                'occurred_at', at_text, 'method', conversation.method,
                'speaker_name', conversation.speaker_name,
                'recipient_name', conversation.recipient_name,
                'message', conversation.message, 'read_back', conversation.read_back
            ) THEN
            RETURN false;
        END IF;
        position := position + 1;
    END LOOP;
    IF position = 0 THEN
        RETURN section IS NULL;
    END IF;
    RETURN jsonb_array_length(entries) = position
        AND section = jsonb_build_object(
            'placement', CASE WHEN check_placement THEN placement ELSE section ->> 'placement' END,
            'entries', entries
        );
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Keep the printed call log in its recorded form.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_same_calls';
END;
$$ LANGUAGE plpgsql;

-- The case is locked at this point. Each append takes that same lock.
CREATE FUNCTION reports_last_call_time(report_key bigint) RETURNS timestamptz AS $$
    SELECT e.recorded_at FROM reports_callentry e
    JOIN reports_report r ON r.case_id = e.case_id
    WHERE r.id = report_key ORDER BY e.sequence DESC LIMIT 1;
$$ LANGUAGE sql STABLE;

CREATE FUNCTION reports_reportversion_log_agrees() RETURNS trigger AS $$
BEGIN
    IF NOT (NEW.content IS JSON OBJECT WITH UNIQUE KEYS)
        OR NEW.signed_at < reports_last_call_time(NEW.report_id)
        OR NOT reports_same_calls(NEW.report_id, NEW.content::jsonb -> 'call_log', true) THEN
        RAISE EXCEPTION 'Issue the current printed call log after its latest entry.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_log_agrees BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_log_agrees();

CREATE FUNCTION reports_revision_fields(
    source jsonb, target_key bigint, proposal reports_amendmentrevision, saving boolean
) RETURNS jsonb AS $$
DECLARE
    labels jsonb := proposal.changes;
    target_report bigint;
    printed jsonb;
BEGIN
    IF jsonb_typeof(labels) = 'array' AND labels -> -1 = '"Printed call log"'::jsonb THEN
        SELECT report_id, content::jsonb -> 'call_log' INTO target_report, printed
        FROM reports_reportversion WHERE id = target_key;
        IF saving AND proposal.saved_at < reports_last_call_time(target_report) THEN
            RAISE EXCEPTION 'Save the proposed log correction after its latest entry.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        IF reports_same_calls(target_report, printed, false) THEN
            RAISE EXCEPTION 'The printed conversations must differ from the version replaced.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        labels := labels - (-1);
        IF labels = '[]'::jsonb AND proposal.amendment_values = '{{}}'::jsonb
            AND jsonb_typeof(source -> 'diagnoses') = 'array'
            AND jsonb_typeof(source -> 'parts') = 'array'
            AND proposal.collection_zone IS NULL AND proposal.collection_instant IS NULL THEN
            RETURN source - ARRAY['version', 'signature', 'addition', 'amendment', 'call_log'];
        END IF;
    END IF;
    RETURN reports_corrected_fields(
        source - 'call_log', proposal.amendment_values, labels,
        proposal.collection_zone, proposal.collection_instant
    );
END;
$$ LANGUAGE plpgsql;
"""

# Replace just the two trigger functions. Use the verified changes list as part
# of a revision's identity, since the new choice has no editable text. Keep all
# other validation, sign-off and attribution checks exactly as in 0010.
REVISION = (
    "CREATE OR REPLACE "
    + AMENDMENTS.DRAFTS[
        AMENDMENTS.DRAFTS.index(
            "FUNCTION reports_amendment_revision_valid()"
        ) : AMENDMENTS.DRAFTS.index("CREATE TRIGGER reports_amendment_revision_valid")
    ]
)
SAVE = (
    REVISION.replace("NEW.amendment_values)", "NEW.amendment_values, NEW.changes)")
    .replace("previous.amendment_values)", "previous.amendment_values, previous.changes)")
    .replace(
        "reports_corrected_fields(source, NEW.amendment_values, NEW.changes,\n"
        "            NEW.collection_zone, NEW.collection_instant)",
        "reports_revision_fields(source, draft.target_id, NEW, true)",
    )
)
ISSUE = (
    AMENDMENTS.ISSUE.replace("NEW.content::jsonb;", "NEW.content::jsonb - 'call_log';")
    .replace("source.content::jsonb;", "source.content::jsonb - 'call_log';")
    .replace(
        "reports_corrected_fields(frozen, head.amendment_values, head.changes,\n"
        "        head.collection_zone, head.collection_instant)",
        "reports_revision_fields(frozen, target.id, head, false)",
    )
)

DROP = """
DROP TRIGGER reports_reportversion_log_agrees ON reports_reportversion;
DROP FUNCTION reports_reportversion_log_agrees();
DROP FUNCTION reports_revision_fields(jsonb, bigint, reports_amendmentrevision, boolean);
DROP FUNCTION reports_last_call_time(bigint);
DROP FUNCTION reports_same_calls(bigint, jsonb, boolean);
DROP TRIGGER reports_amendment_call_placement ON reports_amendmentrevision;
DROP TRIGGER reports_reportversion_call_placement ON reports_reportversion;
DROP FUNCTION reports_hold_call_placement();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE reports_reportversion, reports_amendmentrevision IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted')
        OR EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'call_log')
        OR EXISTS (SELECT FROM reports_amendmentrevision WHERE changes ? 'Printed call log') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0013 with a printed log or a saved correction.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0014_lab_call_log_placement"),
        ("reports", "0012_call_history"),
    ]
    operations = [
        migrations.RunSQL(CALLS + SAVE + ISSUE, REVISION + AMENDMENTS.ISSUE + DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
