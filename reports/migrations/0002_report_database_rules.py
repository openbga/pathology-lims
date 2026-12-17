"""The database rules of reports and their signed versions.

A report, a version and a file are never changed or deleted. As each version is written the
database checks that its number is its case's number, -R and its sequence; that it follows the
report's last version (sequence 1 first; the model's check keeps sequence 1 the original); that its
checksum is the SHA-256 of its content and the content is a JSON document; and that its sign-off
signed this version: the sign-off names the version as its record, has its signer, time and the
meaning of its kind, and its signed facts name the case, the version's number and its checksum. As
each file is written it checks that its checksum is the SHA-256 of the bytes, its size their
length, the bytes a PDF, and that its version's sign-off names this checksum.

reports.services writes them so; the database refuses anything else whatever path writes it. It
decides no workflow: who signs, and when a case may be signed out, are the service's rules.
Unapplying this migration while any report, version or file, or any audit event or access record of
one, is recorded is refused.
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
        RAISE EXCEPTION 'Unapplying reports.0002 requires READ COMMITTED.'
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
            'Refusing to unapply reports.0002: % reports, versions or files and % audit events '
            'or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION reports_report_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A case''s report is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_report_is_kept
    BEFORE UPDATE OR DELETE ON reports_report
    FOR EACH ROW EXECUTE FUNCTION reports_report_is_kept();

CREATE FUNCTION reports_reportversion_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A signed report version is kept as signed: never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_is_kept
    BEFORE UPDATE OR DELETE ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_is_kept();

CREATE FUNCTION reports_reportversion_is_consistent() RETURNS trigger AS $$
DECLARE
    case_number text;
    last_sequence integer;
    signed record;
    expected_meaning text;
    facts jsonb;
    document jsonb;
BEGIN
    SELECT c.number INTO case_number
        FROM reports_report AS r JOIN cases_case AS c ON c.id = r.case_id
        WHERE r.id = NEW.report_id;
    IF NOT FOUND OR NEW.number IS DISTINCT FROM case_number || '-R' || NEW.sequence THEN
        RAISE EXCEPTION 'A report version''s number is its case''s number, -R and its sequence.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT max(sequence) INTO last_sequence
        FROM reports_reportversion WHERE report_id = NEW.report_id;
    IF NEW.sequence IS DISTINCT FROM coalesce(last_sequence, 0) + 1 THEN
        RAISE EXCEPTION 'A report version follows the report''s last version.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.content_sha256 IS DISTINCT FROM
        encode(sha256(convert_to(NEW.content, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'A report version''s checksum is the SHA-256 of its content.'
            USING ERRCODE = 'check_violation';
    END IF;
    BEGIN
        document := NEW.content::jsonb;
    EXCEPTION WHEN invalid_text_representation THEN
        document := NULL;
    END;
    IF jsonb_typeof(document) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'A report version''s content is a JSON document.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- The meaning of each kind of version's sign-off.
    expected_meaning := CASE NEW.kind WHEN 'original' THEN 'signed_out' END;
    SELECT record_type, record_id, meaning, signed_by_id, signed_at, content INTO signed
        FROM core_signoff WHERE id = NEW.signoff_id;
    IF NOT FOUND
        OR signed.record_type IS DISTINCT FROM 'reports.reportversion'
        OR signed.record_id IS DISTINCT FROM NEW.id
        OR signed.signed_by_id IS DISTINCT FROM NEW.signed_by_id
        OR signed.signed_at IS DISTINCT FROM NEW.signed_at
        OR expected_meaning IS NULL
        OR signed.meaning IS DISTINCT FROM expected_meaning THEN
        RAISE EXCEPTION 'A report version is written with the sign-off that signed it.'
            USING ERRCODE = 'check_violation';
    END IF;
    facts := signed.content::jsonb -> 'record';
    IF facts ->> 'case' IS DISTINCT FROM case_number
        OR facts ->> 'version' IS DISTINCT FROM NEW.number
        OR facts ->> 'content_sha256' IS DISTINCT FROM NEW.content_sha256 THEN
        RAISE EXCEPTION 'A report version''s sign-off names its case, number and checksum.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_is_consistent
    BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_is_consistent();

CREATE FUNCTION reports_reportfile_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A signed report version''s PDF is kept as signed: never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportfile_is_kept
    BEFORE UPDATE OR DELETE ON reports_reportfile
    FOR EACH ROW EXECUTE FUNCTION reports_reportfile_is_kept();

CREATE FUNCTION reports_reportfile_is_consistent() RETURNS trigger AS $$
BEGIN
    IF NEW.pdf_sha256 IS DISTINCT FROM encode(sha256(NEW.pdf), 'hex') THEN
        RAISE EXCEPTION 'A report file''s checksum is the SHA-256 of its PDF.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.size IS DISTINCT FROM octet_length(NEW.pdf) THEN
        RAISE EXCEPTION 'A report file''s size is its PDF''s length in bytes.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF substring(NEW.pdf FROM 1 FOR 5) IS DISTINCT FROM decode('255044462d', 'hex') THEN
        RAISE EXCEPTION 'A report file is a PDF.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM reports_reportversion AS v JOIN core_signoff AS s ON s.id = v.signoff_id
        WHERE v.id = NEW.version_id
            AND (s.content::jsonb -> 'record' ->> 'pdf_sha256') = NEW.pdf_sha256
    ) THEN
        RAISE EXCEPTION 'A report file is the PDF its version''s sign-off names.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportfile_is_consistent
    BEFORE INSERT ON reports_reportfile
    FOR EACH ROW EXECUTE FUNCTION reports_reportfile_is_consistent();
"""

DROP = """
DROP TRIGGER IF EXISTS reports_reportfile_is_consistent ON reports_reportfile;
DROP FUNCTION IF EXISTS reports_reportfile_is_consistent();
DROP TRIGGER IF EXISTS reports_reportfile_is_kept ON reports_reportfile;
DROP FUNCTION IF EXISTS reports_reportfile_is_kept();
DROP TRIGGER IF EXISTS reports_reportversion_is_consistent ON reports_reportversion;
DROP FUNCTION IF EXISTS reports_reportversion_is_consistent();
DROP TRIGGER IF EXISTS reports_reportversion_is_kept ON reports_reportversion;
DROP FUNCTION IF EXISTS reports_reportversion_is_kept();
DROP TRIGGER IF EXISTS reports_report_is_kept ON reports_report;
DROP FUNCTION IF EXISTS reports_report_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
