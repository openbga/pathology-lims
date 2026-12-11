"""The rules that tie a release together, whatever path writes its rows (review round 1, SO03).

0002 checks a version's columns against its case, its sign-off's columns and the sign-off's signed
facts; this migration checks what those leave to the writer, as each version is written:

- The sign-off is intact as core.signoffs.intact() defines it, decided in SQL
  (reports_signoff_is_intact): its checksum is the SHA-256 of its content, and its content is the
  JSON document sign() writes, whose record type, record id, meaning, signer (id, name, username
  and roles) and time are the sign-off's columns. The SQL is at least as strict as the Python: a
  number is compared as the text it was written as (PostgreSQL's json type keeps it), so 18.0,
  1.8e1 or true is not the id 18, as the Python's `type(...) is int` refuses them; duplicate keys
  are read as the last one, as Python's json reads them; text PostgreSQL cannot read as JSON, a
  number it cannot read (NaN) and an escape it cannot decode refuse; and a sign-off of a report
  version has exactly the keys sign() writes, each value of the type it writes, so a document
  nested deeper than the Python's parser reads cannot pass. Whatever passes here, intact() holds
  (reports/tests/test_review_round1_storage.py compares the two on every variant).
- The version's content is the version's and the sign-off's: its format, its version (number,
  sequence and kind) as the columns, its case number the report's case's, its patient number the
  case's patient's, and its signature the sign-off's (the signer's id and name, the time, the
  meaning Signed out).
- Every instant the content stores (the signing time, the receipt) is written in the one form the
  application writes and its pages read (reports.content.INSTANT_FORM, of which `instant_form`
  below is a copy: a migration imports no application code, and reports/tests hold the two to the
  same text): the date (month 01-12, day 01-31), `T`, the time with hour 00-23, minute and second
  00-59 and six decimals, and the offset +HH:MM or -HH:MM, with :SS only where the zone's history
  has seconds (2026-12-10T09:05:00.000000-05:00, 1971-12-01T11:15:30.000000-00:44:30). It is
  checked by pattern, and it is the instant it stands for (the version's signing time, the case's
  receipt). A space or a lower-case `t`, `Z`, no offset, an offset without a colon, another
  precision, 24:00, a leap second, month 13 or day 32 is refused, though PostgreSQL reads several
  of them as an instant.

The rows these decide from never change once written (a version, a sign-off, a case's number, a
patient's number), so a version that passes as it is written still passes at commit. Like 0003's
rules, they refuse at an isolation stricter than READ COMMITTED. Each refusal names its rule (the
error's constraint name), so a log names the rule without repeating the message. Unapplying this
migration while any report, version or file, or any audit event or access record of one, is
recorded is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE reports_report, reports_reportversion, reports_reportfile
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying reports.0004 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM reports_report)
             + (SELECT count(*) FROM reports_reportversion)
             + (SELECT count(*) FROM reports_reportfile);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'))
            + (SELECT count(*) FROM core_accessrecord WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply reports.0004: % reports, versions or files and % audit events '
            'or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
-- The keys of a JSON object, each once, in order.
CREATE FUNCTION reports_json_keys(document json) RETURNS text[] AS $$
    SELECT coalesce(array_agg(DISTINCT key ORDER BY key), '{}')
    FROM json_object_keys(document) AS key;
$$ LANGUAGE sql IMMUTABLE STRICT;

-- core.signoffs.intact() of a sign-off of a report version, in SQL (the module docstring).
CREATE FUNCTION reports_signoff_is_intact(signed core_signoff) RETURNS boolean AS $$
DECLARE
    document json;
    signer json;
    facts json;
BEGIN
    IF signed.checksum IS DISTINCT FROM
        encode(sha256(convert_to(signed.content, 'UTF8')), 'hex') THEN
        RETURN false;
    END IF;
    BEGIN
        document := signed.content::json;
        IF json_typeof(document) IS DISTINCT FROM 'object'
            OR reports_json_keys(document) IS DISTINCT FROM
                ARRAY['meaning', 'record', 'record_id', 'record_type', 'signed_at', 'signer']
        THEN
            RETURN false;
        END IF;
        signer := document -> 'signer';
        facts := document -> 'record';
        IF json_typeof(signer) IS DISTINCT FROM 'object'
            OR reports_json_keys(signer) IS DISTINCT FROM
                ARRAY['id', 'name', 'roles', 'username']
            OR json_typeof(facts) IS DISTINCT FROM 'object'
            OR reports_json_keys(facts) IS DISTINCT FROM
                ARRAY['case', 'content_sha256', 'pdf_sha256', 'version']
        THEN
            RETURN false;
        END IF;
        RETURN coalesce(
            json_typeof(document -> 'record_type') = 'string'
            AND document ->> 'record_type' = signed.record_type
            AND json_typeof(document -> 'record_id') = 'number'
            AND document ->> 'record_id' = signed.record_id::text
            AND json_typeof(document -> 'meaning') = 'string'
            AND document ->> 'meaning' = signed.meaning
            AND json_typeof(signer -> 'id') = 'number'
            AND signer ->> 'id' = signed.signed_by_id::text
            AND json_typeof(signer -> 'name') = 'string'
            AND signer ->> 'name' = signed.signer_name
            AND json_typeof(signer -> 'username') = 'string'
            AND signer ->> 'username' = signed.signer_username
            AND json_typeof(signer -> 'roles') = 'string'
            AND signer ->> 'roles' = signed.signer_roles
            AND json_typeof(document -> 'signed_at') = 'string'
            AND document ->> 'signed_at' =
                to_char(signed.signed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')
                    || '+00:00'
            AND json_typeof(facts -> 'case') = 'string'
            AND json_typeof(facts -> 'version') = 'string'
            AND json_typeof(facts -> 'content_sha256') = 'string'
            AND json_typeof(facts -> 'pdf_sha256') = 'string',
            false
        );
    EXCEPTION WHEN data_exception THEN
        -- Not JSON PostgreSQL reads, or an escape it cannot decode: not a sign-off as written.
        RETURN false;
    END;
END;
$$ LANGUAGE plpgsql IMMUTABLE STRICT;

-- A version agrees with its sign-off and its case. Fires after 0002's
-- reports_reportversion_is_consistent (name order), which says a missing or foreign sign-off.
CREATE FUNCTION reports_reportversion_ties_its_release() RETURNS trigger AS $$
DECLARE
    signed core_signoff;
    case_number text;
    patient_number text;
    received timestamptz;
    document jsonb;
    signature jsonb;
    agrees boolean;
    -- The one form of an instant the content stores (reports.content.local_instant).
    -- reports.content.INSTANT_FORM, the same text (the module docstring).
    instant_form constant text := '^(?!0000)[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9][.][0-9]{6}[+-]([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$';
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    SELECT * INTO signed FROM core_signoff WHERE id = NEW.signoff_id;
    SELECT c.number, p.number, c.received_at INTO case_number, patient_number, received
        FROM reports_report AS r
        JOIN cases_case AS c ON c.id = r.case_id
        JOIN patients_patient AS p ON p.id = c.patient_id
        WHERE r.id = NEW.report_id;
    IF signed.id IS NULL OR case_number IS NULL THEN
        RETURN NEW;  -- 0002's rules and the foreign keys refuse it
    END IF;
    IF NOT reports_signoff_is_intact(signed) THEN
        RAISE EXCEPTION 'A report version''s sign-off is intact: its checksum is its content''s, '
            'and its content names its record, meaning, signer and time as its columns do.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    document := NEW.content::jsonb;  -- 0002 refused anything but a JSON object
    signature := document -> 'signature';
    BEGIN
        agrees := coalesce(
            document ->> 'format' = 'pl.report/1'
            AND document -> 'version' = jsonb_build_object(
                'number', NEW.number, 'sequence', NEW.sequence, 'kind', NEW.kind)
            AND jsonb_typeof(document -> 'case' -> 'number') = 'string'
            AND document -> 'case' ->> 'number' = case_number
            AND jsonb_typeof(document -> 'patient' -> 'number') = 'string'
            AND document -> 'patient' ->> 'number' = patient_number
            AND jsonb_typeof(signature -> 'signer' -> 'id') = 'number'
            AND signature -> 'signer' ->> 'id' = NEW.signed_by_id::text
            AND jsonb_typeof(signature -> 'signer' -> 'name') = 'string'
            AND signature -> 'signer' ->> 'name' = signed.signer_name
            AND signature ->> 'meaning' = CASE NEW.kind WHEN 'original' THEN 'Signed out' END
            AND jsonb_typeof(signature -> 'signed_at') = 'string'
            AND signature ->> 'signed_at' ~ instant_form
            AND (signature ->> 'signed_at')::timestamptz = NEW.signed_at
            AND jsonb_typeof(document -> 'case' -> 'received_at') = 'string'
            AND document -> 'case' ->> 'received_at' ~ instant_form
            AND (document -> 'case' ->> 'received_at')::timestamptz = received,
            false
        );
    EXCEPTION WHEN data_exception THEN
        agrees := false;  -- an instant that is not a time
    END;
    IF NOT agrees THEN
        RAISE EXCEPTION 'A report version''s content is its own: its version, case and patient '
            'numbers are its case''s, its signature names the sign-off''s signer, time and '
            'meaning, and each instant it stores is the one it stands for, in its one form.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_ties_its_release
    BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_ties_its_release();
"""

DROP = """
DROP TRIGGER IF EXISTS reports_reportversion_ties_its_release ON reports_reportversion;
DROP FUNCTION IF EXISTS reports_reportversion_ties_its_release();
DROP FUNCTION IF EXISTS reports_signoff_is_intact(core_signoff);
DROP FUNCTION IF EXISTS reports_json_keys(json);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0003_report_history_rules"),
        ("patients", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
