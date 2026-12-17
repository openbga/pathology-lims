"""Preserve the issued report and its destinations when signing additional findings.

Use the existing sign-off, checksum, clock and completeness checks. Replace only the
trigger functions that need to recognize another kind of signature or destination.
The reverse reinstalls the original checks only where no additions have been made.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# These are the trigger bodies of 0002, 0004 and 0007 and the deferred trigger of
# 0003. Keep a single copy for the two directions, including the instant pattern.
RULES = """
CREATE OR REPLACE FUNCTION reports_reportversion_is_consistent() RETURNS trigger AS $$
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
    expected_meaning := CASE NEW.kind WHEN 'original' THEN 'signed_out'
        %(meaning)s END;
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

CREATE OR REPLACE FUNCTION reports_reportversion_ties_its_release() RETURNS trigger AS $$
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
            AND signature ->> 'meaning' = CASE NEW.kind WHEN 'original' THEN 'Signed out'
                %(label)s END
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

CREATE OR REPLACE FUNCTION reports_destination_valid() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NOT EXISTS (
        SELECT 1 FROM reports_reportversion v
        JOIN reports_report r ON r.id = v.report_id
        JOIN cases_case c ON c.id = r.case_id
        JOIN reports_copyrecipient p ON p.case_id = c.id AND p.patient_id = c.patient_id
        WHERE v.id = NEW.version_id AND p.id = NEW.recipient_id AND p.method = NEW.method
            AND p.client_id = NEW.client_id AND p.site_id IS NOT DISTINCT FROM NEW.site_id
            AND p.clinician_id = NEW.clinician_id
            AND NOT EXISTS (SELECT 1 FROM reports_copywithdrawal WHERE recipient_id = p.id)
            AND (%(selection)s reports_copy_matches(
                p.affiliation_id, p.affiliation_revision, NEW.client_id, NEW.site_id,
                NEW.clinician_id, NEW.client_name, NEW.site_name, NEW.clinician_name
            ) %(inheritance)s)
    ) THEN
        RAISE EXCEPTION 'A destination must match a current selection for this version.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER reports_signoff_signs_its_version ON core_signoff;
CREATE CONSTRAINT TRIGGER reports_signoff_signs_its_version
    AFTER INSERT ON core_signoff
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (NEW.record_type = 'reports.reportversion' OR NEW.meaning IN ('signed_out'%(reserved)s))
    EXECUTE FUNCTION reports_signoff_signs_its_version();
"""

# R1 must still match the active directory at release. For an addition, a later
# directory edit must neither redirect a copy nor strand a print or fax instruction.
INHERIT = """
                OR (v.kind = 'addendum' AND EXISTS (
                    SELECT 1 FROM reports_reportversion original
                    JOIN reports_reportdestination issued ON issued.version_id = original.id
                    WHERE original.report_id = v.report_id AND original.sequence = 1
                        AND issued.recipient_id = p.id AND issued.method = NEW.method
                        AND issued.client_id = NEW.client_id
                        AND issued.site_id IS NOT DISTINCT FROM NEW.site_id
                        AND issued.clinician_id = NEW.clinician_id
                        AND issued.client_name = NEW.client_name
                        AND issued.site_name = NEW.site_name
                        AND issued.clinician_name = NEW.clinician_name
                ))
"""

CREATE = RULES % {
    "meaning": "WHEN 'addendum' THEN 'addendum_signed'",
    "label": "WHEN 'addendum' THEN 'Addendum signed'",
    "reserved": ", 'addendum_signed'",
    "selection": "v.kind = 'original' AND",
    "inheritance": INHERIT,
}

CREATE += r"""
-- The case is already held by reports_reportversion_follows_history. Every earlier
-- version is immutable. Use the first one's signature even for an addition to R2.
CREATE FUNCTION reports_reportversion_supplements() RETURNS trigger AS $$
DECLARE
    document jsonb := NEW.content::jsonb;
    addition jsonb := document -> 'addition';
    explanation text := addition ->> 'text';
    results text := addition ->> 'results';
    changes text[] := ARRAY['Addendum text'];
    target_number text;
    original jsonb;
BEGIN
    IF NEW.kind = 'original' THEN
        IF NEW.supplements_id IS NOT NULL OR document ? 'addition' THEN
            RAISE EXCEPTION 'An original report cannot supplement a version or contain an addition.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;

    SELECT number INTO target_number FROM reports_reportversion
        WHERE id = NEW.supplements_id AND report_id = NEW.report_id AND sequence < NEW.sequence;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'An addendum supplements an earlier version of its own report.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT content::jsonb INTO original FROM reports_reportversion
        WHERE report_id = NEW.report_id AND sequence = 1;

    IF results <> '' THEN
        changes := array_append(changes, 'Further-work results');
    END IF;
    IF NOT (NEW.content IS JSON OBJECT WITH UNIQUE KEYS)
        OR explanation IS NULL OR length(explanation) > 10000
        OR normalize(explanation, NFKC) !~ '\S'
        OR results IS NULL OR length(results) > 10000
        OR (results <> '' AND normalize(results, NFKC) !~ '\S')
        OR addition IS DISTINCT FROM jsonb_build_object(
            'target', target_number,
            'original', jsonb_build_object(
                'version', original -> 'version', 'signature', original -> 'signature'),
            'text', explanation, 'results', results, 'changes', changes
        ) THEN
        RAISE EXCEPTION 'Keep the target, original signature, addendum text and exact change list.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- The existing agreement check ties each value to its column. Do not allow
    -- additional fields in an addendum's signature or nonintegral identifiers.
    IF jsonb_typeof(document -> 'signature') IS DISTINCT FROM 'object'
        OR jsonb_typeof(document #> '{signature,signer}') IS DISTINCT FROM 'object'
        OR reports_json_keys(NEW.content::json -> 'signature')
            IS DISTINCT FROM ARRAY['meaning', 'signed_at', 'signer']
        OR reports_json_keys(NEW.content::json #> '{signature,signer}')
            IS DISTINCT FROM ARRAY['id', 'name']
        OR NEW.content::json #>> '{version,sequence}' IS DISTINCT FROM NEW.sequence::text
        OR NEW.content::json #>> '{signature,signer,id}' IS DISTINCT FROM NEW.signed_by_id::text THEN
        RAISE EXCEPTION 'An addendum keeps exactly its own version and signature fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF (document - ARRAY['signature', 'version', 'addition']) IS DISTINCT FROM
        (original - ARRAY['signature', 'version']) THEN
        RAISE EXCEPTION 'An addendum keeps the original findings and report details.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_supplements BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_supplements();
"""

DROP = (
    """
DROP TRIGGER reports_reportversion_supplements ON reports_reportversion;
DROP FUNCTION reports_reportversion_supplements();
"""
    + RULES % {"meaning": "", "label": "", "reserved": "", "selection": "", "inheritance": ""}
)

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE core_signoff, reports_reportversion IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying reports.0008 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM reports_reportversion WHERE kind = 'addendum')
        OR EXISTS (SELECT 1 FROM core_signoff WHERE meaning = 'addendum_signed')
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE action = 'report.addendum_signed') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0008 while addendum history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0011_addendum_signed"),
        ("reports", "0007_delivery_history"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="reportversion",
            name="report_version_kind",
        ),
        migrations.AddField(
            model_name="reportversion",
            name="supplements",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="addenda",
                to="reports.reportversion",
            ),
        ),
        migrations.AlterField(
            model_name="reportversion",
            name="kind",
            field=models.CharField(
                choices=[("original", "Original"), ("addendum", "Addendum")],
                editable=False,
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["original", "addendum"])),
                name="report_version_kind",
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
